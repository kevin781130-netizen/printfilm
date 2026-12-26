"""FP180-SLICE2：GET /projects/{pid}/production/shots/{shot}/assets（單鏡資產唯讀端點）。

前端 ProductionPanel 以這個端點取代「shot.asset_ids ＋ view.assets」自行組合；端點必須：
依 asset_ids 順序回傳、遺失的資產以 present=false 明示（不得靜默略過）、帶專案存取權檢查。
"""
from __future__ import annotations

from tests.test_uni08_production_dispatch import SHOT, d  # noqa: F401

pytestmark = __import__("pytest").mark.asyncio


def _url(pid, shot=SHOT):
    return f"/api/printfilm-studio/projects/{pid}/production/shots/{shot}/assets"


async def test_assets_follow_shot_asset_ids_order_with_revisions(d):
    doc, version = await d.load()
    shot = doc["production"]["shots"][SHOT]
    res = await d.client.get(_url(d.pid), headers=d.hdr(d.owner))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["shot_id"] == SHOT and body["project_id"] == d.pid
    assert body["document_version"] == version
    assert body["asset_ids"] == shot["asset_ids"] and shot["asset_ids"]
    assert [a["asset_id"] for a in body["assets"]] == shot["asset_ids"]
    assert body["asset_revisions"] == shot["asset_revisions"]
    for entry in body["assets"]:
        canvas_asset = doc["production"]["assets"][entry["asset_id"]]
        assert entry["present"] is True
        assert entry["revision"] == canvas_asset["revision"] and entry["status"] == canvas_asset["status"]
        assert entry["name"] == canvas_asset["name"] and entry["kind"] == canvas_asset["kind"]


async def test_missing_asset_is_reported_not_skipped(d):
    doc, _ = await d.load()
    doc["production"]["shots"][SHOT]["asset_ids"] = [*doc["production"]["shots"][SHOT]["asset_ids"], "ghost-asset"]
    await d.store(doc)
    body = (await d.client.get(_url(d.pid), headers=d.hdr(d.owner))).json()
    assert body["assets"][-1] == {"asset_id": "ghost-asset", "present": False}
    assert body["asset_ids"][-1] == "ghost-asset"
    assert all(a["present"] for a in body["assets"][:-1])


async def test_empty_asset_ids_gives_empty_list(d):
    doc, _ = await d.load()
    doc["production"]["shots"][SHOT]["asset_ids"] = []
    await d.store(doc)
    body = (await d.client.get(_url(d.pid), headers=d.hdr(d.owner))).json()
    assert body["assets"] == [] and body["asset_ids"] == []


async def test_reflects_asset_revision_change_after_store(d):
    doc, _ = await d.load()
    aid = doc["production"]["shots"][SHOT]["asset_ids"][0]
    doc["production"]["assets"][aid]["revision"] = 9
    await d.store(doc)
    body = (await d.client.get(_url(d.pid), headers=d.hdr(d.owner))).json()
    assert body["assets"][0]["revision"] == 9
    assert body["asset_revisions"][aid] != 9      # 鏡頭仍綁舊版 → 前端據此判「版本過期」


async def test_unknown_shot_is_404_shot_not_found(d):
    res = await d.client.get(_url(d.pid, "no-such-shot"), headers=d.hdr(d.owner))
    assert res.status_code == 404 and res.json()["detail"]["code"] == "SHOT_NOT_FOUND"


async def test_operator_member_can_read_outsider_cannot(d):
    assert (await d.client.get(_url(d.pid), headers=d.hdr(d.operator))).status_code == 200
    denied = await d.client.get(_url(d.pid), headers=d.hdr(d.outsider))
    assert denied.status_code in (403, 404)
    assert "assets" not in denied.json()


async def test_requires_authentication(d):
    res = await d.client.get(_url(d.pid))
    assert res.status_code in (401, 403)


async def test_other_project_shot_does_not_leak(d):
    res = await d.client.get(_url(d.other_pid), headers=d.hdr(d.owner))
    assert res.status_code in (403, 404)


async def test_project_without_canvas_is_404_canvas_not_found(d):
    res = await d.client.get(_url(d.other_pid), headers=d.hdr(d.outsider))
    assert res.status_code == 404 and res.json()["detail"]["code"] == "CANVAS_NOT_FOUND"
