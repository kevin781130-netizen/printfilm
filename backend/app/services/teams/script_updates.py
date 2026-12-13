"""按集原子更新 JSON，不在模型调用期间持有数据库写锁。"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_drama import DramaProject, DramaScript


async def locked_script(db: AsyncSession, project_id: int) -> DramaScript:
    """从最新数据库版本读改写，避免不同集互相覆盖。"""
    row = (await db.execute(select(DramaScript).where(DramaScript.project_id == project_id).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="剧本不存在")
    return row


def episode_rows(content: dict | list | None) -> list[dict]:
    if content is None or content == {}:
        return []
    raw = content.get("episodes") if isinstance(content, dict) else content
    if not isinstance(raw, list):
        raise HTTPException(409, "分集格式损坏，无法安全保存")
    rows = []
    seen = set()
    for index, row in enumerate(raw, 1):
        if not isinstance(row, dict):
            raise HTTPException(409, f"第 {index} 条分集格式损坏")
        number = episode_number(row.get("episodeNumber", index))
        if number in seen:
            raise HTTPException(409, f"第 {number} 集编号重复，无法安全保存")
        seen.add(number)
        for field in ("title", "creative", "summary", "body", "content"):
            if row.get(field) is not None and not isinstance(row[field], str):
                raise HTTPException(409, f"第 {number} 集 {field} 格式损坏")
        rows.append({**row, "episodeNumber": number})
    return rows


def episode_number(value: object) -> int:
    text = str(value).strip()
    if not (text.isascii() and text.isdecimal() and len(text) <= 3 and 1 <= int(text) <= 120):
        raise HTTPException(409, "分集编号无效，无法安全匹配")
    return int(text)


async def patch_episode_body(db: AsyncSession, project_id: int, episode_number: int, patch: dict) -> dict:
    """仅更新明确提交的字段，空字符串表示清空，其他集和扩展数据保持原样。"""
    script = await locked_script(db, project_id)
    rows = episode_rows(script.episode_content)
    item = next((row for row in rows if int(row.get("episodeNumber") or 0) == episode_number), None)
    changes = {k: v for k, v in patch.items() if k in {"title", "creative", "summary", "body"} and v is not None}
    if not changes or not 1 <= episode_number <= 120:
        raise HTTPException(422, "请提供有效集号和分集内容")
    params = dict(script.params or {})
    raw_versions = params.get("episode_versions")
    if raw_versions is not None and not isinstance(raw_versions, dict):
        raise HTTPException(409, "分集版本格式损坏")
    versions = dict(raw_versions or {})
    version = versions.get(str(episode_number), 0)
    if type(version) is not int or version < 0:
        raise HTTPException(409, "分集版本损坏")
    if item is not None and all(item.get(k) == v for k, v in changes.items()):
        return {**item, "version": version}
    if patch.get("version") is not None and int(patch["version"]) != version:
        raise HTTPException(status_code=409, detail="本集内容已更新，请刷新后再保存")
    if item is None:
        item = {"episodeNumber": episode_number, "title": f"第 {episode_number} 集", "origin": "manual"}
        rows.append(item)
        rows.sort(key=lambda row: row["episodeNumber"])
    item.update(changes)
    project = (await db.execute(select(DramaProject).where(DramaProject.id == project_id)
               .with_for_update().execution_options(populate_existing=True))).scalar_one()
    summary = script.summary or {}
    project_params = project.params or {}
    counts = (summary.get("episodeCount"), params.get("episode_count"), project_params.get("episode_count"))
    total = max(row["episodeNumber"] for row in rows)
    for value in counts:
        text = str(value).strip()
        if text.isascii() and text.isdecimal() and len(text) <= 3 and int(text) <= 120:
            total = max(total, int(text))
    if script.summary is not None:
        script.summary = {**summary, "episodeCount": total}
    project.params = {**project_params, "episode_count": total}
    params["episode_count"] = total
    container = dict(script.episode_content) if isinstance(script.episode_content, dict) else {}
    container["episodes"] = rows
    script.episode_content = container
    versions[str(episode_number)] = version + 1
    params["episode_versions"] = versions
    script.params = params
    await db.flush()
    return {**item, "version": version + 1}


def set_episode_job_state(script: DramaScript, episode_number: int, status: str, **extra) -> None:
    """单集生成状态分别保存，不再用单一全剧槽位阻止其他集并行。"""
    params = dict(script.params or {})
    jobs = dict(params.get("episode_jobs") or {})
    jobs[str(episode_number)] = {"status": status, **extra}
    params["episode_jobs"] = jobs
    script.params = params


def bump_episode_versions(script: DramaScript, numbers: list[int]) -> None:
    """模型写回同样更新内容版本，生成前的旧草稿不能覆盖新正文。"""
    params = dict(script.params or {})
    versions = dict(params.get("episode_versions") or {})
    for number in set(numbers):
        if number > 0:
            versions[str(number)] = int(versions.get(str(number), 0)) + 1
    params["episode_versions"] = versions
    script.params = params
