"""UNI-10 S5：前端 Production 面板所使用的正式 REST 契約，完整使用者旅程（SQLite + 真實 PostgreSQL 16）。

登入（/api/auth/login）→ 開啟專案（/production/status）→ 選 Shot → 資產／分鏡／Previs 已就緒 → 派發 →
查詢任務 → 上游完成 → S2 自動 QC → Canvas 回寫 → 播放用成片 → 取消／重試／恢復。
同時產生／校驗前端測試使用的契約快照（frontend/tests/fixtures/production-contract.json）：
前端測試以這份「真實後端回應」驗證解析與狀態映射，後端欄位改動會讓本測試失敗，避免前後端契約漂移。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
from sqlalchemy import select

from app.models import User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio.production_pipeline import create_storyboard_shot, render_previs_3d
from app.services import production_writeback as pw
from app.services.auth import hash_password
from tests.test_uni08_production_dispatch import SHOT, D, d  # noqa: F401
from tests.test_uni09_production_recovery import (
    _cancel_cycle, _finish_upstream, _poll, _shot, _submit,
)

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "tests" / "fixtures" / "production-contract.json"
PASSWORD = "S5-flow-pass"
BASE = "/api/printfilm-studio/projects"


def _shape(value, path="$"):
    """回應的結構指紋：dict 的鍵路徑（以資產／Shot 為鍵的 map 正規化為 *），不含具體值。"""
    out = set()
    if isinstance(value, dict):
        for k, v in value.items():
            key = "*" if path.endswith((".assets", ".shots")) else k
            out |= _shape(v, f"{path}.{key}")
    elif isinstance(value, list):
        out.add(f"{path}[]")
        for item in value[:1]:
            out |= _shape(item, f"{path}[]")
    else:
        out.add(f"{path}:{type(value).__name__ if value is not None else 'null'}")
    return out


async def _login(d: D, user_id: int) -> dict[str, str]:
    """以真實登入端點取得 token（不使用測試用簽發捷徑）。"""
    from app.api.auth import router as auth_router

    app = d.client._transport.app
    if not getattr(d, "_auth_mounted", False):
        app.include_router(auth_router, prefix="/api")
        d._auth_mounted = True
    async with d.factory() as db:
        user = await db.get(User, user_id)
        user.hashed_password = hash_password(PASSWORD)
        email = user.email
        await db.commit()
    res = await d.client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _add_shot(d: D, shot_id: str, order: int) -> None:
    doc, _ = await d.load()
    doc, _ = create_storyboard_shot(doc, project_id=d.pid, shot_id=shot_id, order=order, title=f"镜头{order}",
                                    prompt="第二镜", asset_ids=["char-hero"], duration=5,
                                    approval_status="approved")
    doc, _ = render_previs_3d(doc, project_id=d.pid, shot_id=shot_id, output_dir=d.static / "generated" / f"p{d.pid}" / "previs")
    await d.store(doc)


def _body(view_shot: dict, **over) -> dict:
    return {"model_id": "wan2.1-t2v", "expected_previs_sha256": view_shot["previs"]["sha256"],
            "expected_storyboard_revision": view_shot["revision"], **over}


async def test_logged_in_user_full_journey_open_dispatch_qc_writeback_reopen(d):
    cap: dict[str, object] = {}
    hdr = await _login(d, d.operator)
    root = f"{BASE}/{d.pid}/production"

    # 開啟專案：階段 1–3 的資產／分鏡／Previs 與階段 4 狀態皆為後端持久化結果
    view = (await d.client.get(f"{root}/status", headers=hdr)).json()
    cap["view_ready"] = view
    shot = view["shots"][SHOT]
    assert view["assets"]["char-hero"]["status"] == "confirmed" and shot["asset_ids"] == ["char-hero"]
    assert shot["previs"]["sha256"] and shot["previs"]["storyboard_revision"] == shot["revision"] and not shot["previs"]["stale"]
    assert "artifact_path" not in shot["previs"] and shot["video_task"] is None and shot["video"] is None
    assert view["status"]["needs_video"] == [SHOT] and not view["status"]["complete"]

    # 派發：前端只送綁定與參數＋client_request_id；Billing Owner 由後端推導
    cid = "s5-journey-dispatch-1"
    res = await d.client.post(f"{root}/shots/{SHOT}/video", headers=hdr, json=_body(shot, client_request_id=cid))
    assert res.status_code == 202, res.text
    out = res.json()
    cap["dispatch"] = out
    assert out["billing_owner_id"] == d.owner and out["operator_user_id"] == d.operator
    replay = await d.client.post(f"{root}/shots/{SHOT}/video", headers=hdr, json=_body(shot, client_request_id=cid))
    assert replay.status_code == 202 and replay.json()["replayed"] is True and replay.json()["task_id"] == out["task_id"]
    assert (await d.counts())["tasks"] == 1
    forged = await d.client.post(f"{root}/shots/{SHOT}/video", headers=hdr, json=_body(shot, billing_owner_id=d.operator))
    assert forged.status_code == 422  # 前端無法傳入／覆蓋 billing_owner_id

    # 查詢任務：派發後 pending → 提交上游後進行中
    st = (await d.client.get(f"{root}/shots/{SHOT}/task", headers=hdr)).json()
    cap["task_pending"] = st
    assert st["shot_task"]["status"] == "pending" and st["retry"]["eligible"] is False and st["retry"]["code"] == "SHOT_TASK_IN_FLIGHT"
    from app.services.tasks import executor
    await executor.execute_task_run(out["platform_task_id"])
    st = (await d.client.get(f"{root}/shots/{SHOT}/task", headers=hdr)).json()
    cap["task_running"] = st
    assert st["task"]["status"] == "awaiting_poll" and st["upstream"]["terminated"] is False and st["upstream"]["provider_task_id"].startswith("local-video:")

    # 上游完成 → S2 自動 QC → 回寫；任務成片可播放
    await _finish_upstream(d, "job-1")
    await _poll(d, out["platform_task_id"])
    st = (await d.client.get(f"{root}/shots/{SHOT}/task", headers=hdr)).json()
    cap["task_done"] = st
    assert st["task"]["status"] == "succeeded" and st["task"]["writeback"] == "written" and st["shot_task"]["status"] == "completed"
    cap["cancel_terminal"] = (await d.client.post(f"{root}/shots/{SHOT}/cancel", headers=hdr, json={})).json()
    assert cap["cancel_terminal"]["result"] == "already_terminal"

    # 重開專案：以後端結果還原，成片 QC PASS 且屬於該任務
    reopened = (await d.client.get(f"{root}/status", headers=hdr)).json()
    cap["view_done"] = reopened
    video = reopened["shots"][SHOT]["video"]
    assert video["qc_status"] == "PASS" and video["task_id"] == out["task_id"] and "media_path" not in video and video["output_url"]
    assert reopened["status"]["qc_complete"] is True and reopened["document_version"] > view["document_version"]
    file = d.static / video["output_url"].split("/static/", 1)[1]
    assert file.is_file() and file.stat().st_size > 0  # 前端預覽使用的 URL 對應真實檔案

    # 未授權（未登入／非成員）
    assert (await d.client.get(f"{root}/status")).status_code == 401
    other = await _login(d, d.outsider)
    assert (await d.client.get(f"{root}/status", headers=other)).status_code in {403, 404}
    _persist_or_check(cap)


async def test_cancel_retry_and_resume_through_formal_endpoints(d):
    await _add_shot(d, "shot-02", 2)
    hdr = await _login(d, d.owner)
    root = f"{BASE}/{d.pid}/production"
    cap: dict[str, object] = {}

    async def shot(sid):
        return (await d.client.get(f"{root}/status", headers=hdr)).json()["shots"][sid]

    # 取消：進行中 → 請求取消 → 上游確認後 cancelled（不是請求當下就宣稱）
    s1 = await shot(SHOT)
    out = (await d.client.post(f"{root}/shots/{SHOT}/video", headers=hdr, json=_body(s1, client_request_id="c1"))).json()
    from app.services.tasks import executor
    await executor.execute_task_run(out["platform_task_id"])
    cancel = await d.client.post(f"{root}/shots/{SHOT}/cancel", headers=hdr, json={"task_id": out["task_id"]})
    assert cancel.status_code == 200 and cancel.json()["result"] == "cancel_requested"
    cap["cancel_requested"] = cancel.json()
    mid = (await d.client.get(f"{root}/shots/{SHOT}/task", headers=hdr)).json()
    assert mid["task"]["status"] == "cancel_requested" and mid["shot_task"]["status"] == "pending"
    await _cancel_cycle(d)
    done = (await d.client.get(f"{root}/shots/{SHOT}/task", headers=hdr)).json()
    cap["task_cancelled"] = done
    assert done["shot_task"]["status"] == "cancelled" and done["upstream"]["terminated"] is True
    assert done["retry"]["eligible"] is True and done["retry"]["mode"] == "redispatch"

    # 重試：新 task_id，完成後 QC PASS 回寫
    s1 = await shot(SHOT)
    retry = await d.client.post(f"{root}/shots/{SHOT}/retry", headers=hdr, json=_body(s1, client_request_id="r1", retry_of=out["task_id"]))
    assert retry.status_code == 202, retry.text
    cap["retry"] = retry.json()
    assert retry.json()["task_id"] != out["task_id"] and retry.json()["retry_of"] == out["task_id"] and retry.json()["attempt"] == 2
    await executor.execute_task_run(retry.json()["platform_task_id"])
    await _finish_upstream(d, "job-2")
    await _poll(d, retry.json()["platform_task_id"])
    final = await shot(SHOT)
    assert final["video_task"]["status"] == "completed" and final["video"]["qc_status"] == "PASS" and final["video"]["task_id"] == retry.json()["task_id"]

    # 失敗 → eligibility 與失敗詳情
    s2 = await shot("shot-02")
    out2 = (await d.client.post(f"{root}/shots/shot-02/video", headers=hdr, json=_body(s2, client_request_id="f1"))).json()
    await executor.execute_task_run(out2["platform_task_id"])
    await _finish_upstream(d, "job-3", "failed")
    await _poll(d, out2["platform_task_id"])
    failed = (await d.client.get(f"{root}/shots/shot-02/task", headers=hdr)).json()
    cap["task_failed"] = failed
    assert failed["shot_task"]["status"] == "failed" and failed["failure"]["retryable"] is True
    elig = (await d.client.get(f"{root}/shots/shot-02/retry-eligibility", headers=hdr)).json()
    cap["eligibility"] = elig
    assert elig["eligible"] is True and elig["task_id"] == out2["task_id"]

    # 恢復：自動回寫放棄（giveup）→ 以 retry 入口恢復
    s2 = await shot("shot-02")
    out3 = (await d.client.post(f"{root}/shots/shot-02/retry", headers=hdr, json=_body(s2, client_request_id="r2", retry_of=out2["task_id"]))).json()
    await executor.execute_task_run(out3["platform_task_id"])
    await _finish_upstream(d, "job-4")
    import pytest
    mp = pytest.MonkeyPatch()
    try:
        async def _broken(*a, **k):
            raise RuntimeError("canvas storage unavailable")
        mp.setattr(pw, "MAX_ATTEMPTS", 2)
        mp.setattr(pw, "_compute_new_document", _broken)
        await _poll(d, out3["platform_task_id"])
        async with d.factory() as db:
            await pw.reconcile_production_video_tasks(db)
    finally:
        mp.undo()
    giveup = (await d.client.get(f"{root}/shots/shot-02/task", headers=hdr)).json()
    cap["task_giveup"] = giveup
    assert giveup["task"]["writeback"] == "giveup" and giveup["retry"]["mode"] == "recover_giveup" and giveup["retry"]["eligible"]
    s2 = await shot("shot-02")
    assert s2["video_task"]["status"] == "pending"  # 視圖仍顯示進行中，前端必須用 retry.mode 顯示「恢復」
    resumed = await d.client.post(f"{root}/shots/shot-02/retry", headers=hdr, json=_body(s2, client_request_id="r3", retry_of=out3["task_id"]))
    assert resumed.status_code == 202, resumed.text
    await executor.execute_task_run(resumed.json()["platform_task_id"])
    await _finish_upstream(d, "job-5")
    await _poll(d, resumed.json()["platform_task_id"])
    s2 = await shot("shot-02")
    assert s2["video"]["qc_status"] == "PASS" and s2["video"]["task_id"] == resumed.json()["task_id"]

    # QC 失敗路徑（壞檔）→ qc_failed，不得出現可播放成片
    await _add_shot(d, "shot-03", 3)
    d.server.video_bytes = b"not a video" * 200
    s3 = await shot("shot-03")
    out4 = (await d.client.post(f"{root}/shots/shot-03/video", headers=hdr, json=_body(s3, client_request_id="q1"))).json()
    await executor.execute_task_run(out4["platform_task_id"])
    await _finish_upstream(d, "job-6")
    await _poll(d, out4["platform_task_id"])
    qc = (await d.client.get(f"{root}/shots/shot-03/task", headers=hdr)).json()
    cap["task_qc_failed"] = qc
    s3 = await shot("shot-03")
    assert s3["video_task"]["status"] == "qc_failed" and s3["video"] is None and qc["failure"]["category"] == "qc_failed"
    _persist_or_check(cap)


def _persist_or_check(cap: dict) -> None:
    """契約快照：UPDATE_PRODUCTION_CONTRACT=1 時合併寫入；否則校驗快照中對應鍵的結構與真實回應一致。"""
    existing = json.loads(FIXTURE.read_text(encoding="utf-8")) if FIXTURE.is_file() else {}
    if os.environ.get("UPDATE_PRODUCTION_CONTRACT") == "1":
        existing.update(cap)
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(existing, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        return
    assert existing, "contract fixture missing; run with UPDATE_PRODUCTION_CONTRACT=1"
    for name, live in cap.items():
        assert name in existing, f"fixture missing {name}"
        assert _shape(existing[name]) == _shape(live), f"contract drift in {name}: {sorted(_shape(existing[name]) ^ _shape(live))[:6]}"
