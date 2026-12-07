# -*- coding: utf-8 -*-
"""PATCH 分镜：改旁白作废对应音源（外部 TTS 整片音轨 / 内置口播视频），任何编辑都要把终态打回对应阶段。"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.projects import clip_shot_bgm, update_shot
from app.config import get_settings
from app.models import Project, ProjectStatus, Shot, ShotStatus, Template
from app.schemas import ShotUpdate
from app.services.seedance_segments import apply_segment_script_edit, narration_from_script, replace_narration_in_script

from tests.conftest import make_user

NEW_NARRATION = "这是全新的旁白内容"


def _script(narration: str) -> str:
    """按产品同一套规范化生成分镜脚本（含旁白段），与弹窗保存的格式一致。"""
    return apply_segment_script_edit(
        replace_narration_in_script("", narration), bgm_mood=clip_shot_bgm("neutral")
    )["segment_script"]


async def _make_done_project(db: AsyncSession, user, tmp_path: Path) -> tuple[Project, Shot, Shot]:
    """构造 DONE 项目：两镜均有图/视频/尾帧/配音与脚本，整片连贯音轨及旧视频文件存在。"""
    tpl = Template(id="tpl-demote-1", name="作废测试模板", style_prefix="x")
    db.add(tpl)
    await db.flush()
    project = Project(
        user_id=user.id,
        template_id=tpl.id,
        source_text="测试",
        status=ProjectStatus.DONE,
        final_video_url="/static/final.mp4",
    )
    db.add(project)
    await db.flush()
    shots = []
    for no in (1, 2):
        script = _script(f"旧旁白{no}")
        shot = Shot(
            project_id=project.id,
            shot_no=no,
            narration=f"旧旁白{no}",
            segment_script=script,
            video_prompt=script,
            duration=3.0,
            bgm_mood="neutral",
            image_url=f"/static/p{project.id}/old_{no}.png",
            image_ark_url=f"http://up/old_{no}.png",
            video_url=f"/static/p{project.id}/v_{no}.mp4",
            last_frame_url=f"/static/p{project.id}/last_{no}.png",
            audio_url=f"/static/p{project.id}/full_narration.mp3",
            status=ShotStatus.VIDEO_READY,
        )
        db.add(shot)
        shots.append(shot)
    await db.flush()
    (tmp_path / "full_narration.mp3").write_bytes(b"x" * 3000)
    for no in (1, 2):
        (tmp_path / f"v_{no}.mp4").write_bytes(b"old-video")
    return project, shots[0], shots[1]


def _snapshot(shot: Shot) -> dict:
    """镜头的视频/画面/脚本相关字段快照，用于证明未受影响。"""
    return {k: getattr(shot, k) for k in (
        "narration", "segment_script", "video_prompt", "duration", "image_url", "image_ark_url",
        "video_url", "last_frame_url", "video_skip_reason", "status",
    )}


@pytest.fixture
def native_audio(monkeypatch):
    """切换科普 full 口播来源：True=Seedance 视频内置口播，False=外部 TTS。"""
    def _set(enabled: bool) -> None:
        monkeypatch.setattr(get_settings(), "kepu_seedance_native_audio", enabled)
    return _set


@pytest.mark.asyncio
async def test_narration_edit_invalidates_continuous_audio(
    db_session: AsyncSession, monkeypatch, tmp_path, native_audio
) -> None:
    """外部 TTS：改旁白后旧整片音轨删除、所有镜头 audio_url 清空、成片作废、回退到需重配音；视频保留。"""
    native_audio(False)
    user = await make_user(db_session)
    project, shot1, shot2 = await _make_done_project(db_session, user, tmp_path)
    monkeypatch.setattr("app.services.storage.project_dir", lambda _pid: tmp_path)
    before1 = _snapshot(shot1)

    await update_shot(project.id, shot1.id, ShotUpdate(narration=NEW_NARRATION), db=db_session, user=user)

    assert not (tmp_path / "full_narration.mp3").exists()
    await db_session.refresh(shot1)
    await db_session.refresh(shot2)
    assert shot1.audio_url is None
    assert shot2.audio_url is None  # 整片连贯音轨，姊妹镜同步失效
    # 外部 TTS 的视频不含口播：视频、尾帧、脚本维持原样
    assert shot1.video_url == before1["video_url"]
    assert shot1.last_frame_url == before1["last_frame_url"]
    assert shot1.segment_script == before1["segment_script"]
    assert shot1.status == ShotStatus.VIDEO_READY
    await db_session.refresh(project)
    assert project.final_video_url is None
    assert project.status == ProjectStatus.SCRIPT_READY  # assets 阶段：需重配音


@pytest.mark.asyncio
async def test_native_audio_narration_edit_invalidates_shot_video(
    db_session: AsyncSession, monkeypatch, tmp_path, native_audio
) -> None:
    """内置口播：改旁白写回该镜生成脚本并作废该镜旧视频，项目退回视频阶段；其他镜头与旧文件不动。"""
    native_audio(True)
    user = await make_user(db_session)
    project, shot1, shot2 = await _make_done_project(db_session, user, tmp_path)
    monkeypatch.setattr("app.services.storage.project_dir", lambda _pid: tmp_path)
    before1, before2 = _snapshot(shot1), _snapshot(shot2)

    await update_shot(project.id, shot1.id, ShotUpdate(narration=NEW_NARRATION), db=db_session, user=user)

    await db_session.refresh(shot1)
    await db_session.refresh(shot2)
    # 旧视频（含旧口播）与依赖它的尾帧引用作废；画面素材与隐私结论保留
    assert shot1.video_url is None
    assert shot1.last_frame_url is None
    assert shot1.status == ShotStatus.IMAGE_READY
    assert shot1.image_url == before1["image_url"]
    assert shot1.image_ark_url == before1["image_ark_url"]
    assert shot1.video_skip_reason == before1["video_skip_reason"]
    # 新旁白同步到视频阶段实际使用的生成来源（segment_script 优先，其次 video_prompt）
    assert shot1.narration == NEW_NARRATION
    assert narration_from_script(shot1.segment_script) == NEW_NARRATION
    assert narration_from_script(shot1.video_prompt) == NEW_NARRATION
    assert shot1.segment_script.splitlines()[:2] == before1["segment_script"].splitlines()[:2]
    # 其他镜头完全不受影响（音轨为整片共用，按既有规则一并清空）
    after2 = _snapshot(shot2)
    assert after2 == before2
    assert shot2.audio_url is None
    # 旧视频实体文件保留，不做物理删除
    assert (tmp_path / "v_1.mp4").read_bytes() == b"old-video"
    assert (tmp_path / "v_2.mp4").read_bytes() == b"old-video"
    await db_session.refresh(project)
    assert project.final_video_url is None
    assert project.status == ProjectStatus.IMAGE_READY  # videos 阶段：需重生成该镜视频


@pytest.mark.asyncio
async def test_native_audio_unchanged_narration_keeps_video(
    db_session: AsyncSession, monkeypatch, tmp_path, native_audio
) -> None:
    """内置口播：旁白文本未实际变化（仅首尾空白）时不作废视频、不改脚本。"""
    native_audio(True)
    user = await make_user(db_session)
    project, shot1, shot2 = await _make_done_project(db_session, user, tmp_path)
    monkeypatch.setattr("app.services.storage.project_dir", lambda _pid: tmp_path)
    before1, before2 = _snapshot(shot1), _snapshot(shot2)

    await update_shot(project.id, shot1.id, ShotUpdate(narration=f"  {shot1.narration} "), db=db_session, user=user)

    await db_session.refresh(shot1)
    await db_session.refresh(shot2)
    after1 = _snapshot(shot1)
    assert {k: v for k, v in after1.items() if k != "narration"} == {k: v for k, v in before1.items() if k != "narration"}
    assert after1["narration"].strip() == before1["narration"]
    assert _snapshot(shot2) == before2
    assert (tmp_path / "full_narration.mp3").exists()
    await db_session.refresh(project)
    assert project.status == ProjectStatus.VIDEO_READY  # 素材齐全：仍可直接合成


@pytest.mark.asyncio
async def test_img_prompt_edit_demotes_done_project(db_session: AsyncSession) -> None:
    """改首帧提示词：清下游素材，DONE 项目必须回退而非保留完成态。"""
    user = await make_user(db_session)
    tpl = Template(id="tpl-demote-2", name="作图废测试模板", style_prefix="x")
    db_session.add(tpl)
    await db_session.flush()
    project = Project(
        user_id=user.id,
        template_id=tpl.id,
        source_text="测试",
        status=ProjectStatus.DONE,
        final_video_url="/static/final2.mp4",
    )
    db_session.add(project)
    await db_session.flush()
    shot = Shot(
        project_id=project.id,
        shot_no=1,
        img_prompt="旧图提示",
        image_url="/static/old.png",
        video_url="/static/old.mp4",
        status=ShotStatus.VIDEO_READY,
    )
    db_session.add(shot)
    await db_session.flush()

    await update_shot(
        project.id,
        shot.id,
        ShotUpdate(img_prompt="全新的画面要求"),
        db=db_session,
        user=user,
    )

    await db_session.refresh(shot)
    assert shot.image_url is None
    assert shot.video_url is None
    assert shot.status == ShotStatus.PENDING
    await db_session.refresh(project)
    assert project.final_video_url is None
    assert project.status != ProjectStatus.DONE
