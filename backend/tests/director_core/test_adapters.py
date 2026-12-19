"""KNIFE 01-B tests：三套舊 Shot Adapter。

fixture 皆取自真實定義：
- production：直接呼叫真實的 upsert_asset / confirm_asset / create_storyboard_shot / update_shot_director_fields
  （app/printfilm_studio/production_pipeline.py:273,347,426,449）；previs / video_task 欄位鍵取自
  production_pipeline.py:660-673、136-147。
- 舊 shots：真實 ORM ``app.models.Shot``（models.py:155-181），並以欄位清單守門測試防漂移。
- fragment：真實 ORM ``DramaEpisodeFragment`` / ``DramaFragmentAssetRef``（models_drama.py:161-200）。
沒有 PostgreSQL，因此「真實資料庫資料」未驗證（PARTIAL）；以上皆為依真實 Schema 建的記憶體物件。
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel, ConfigDict

from app.director_core import adapters as ad
from app.models import Shot
from app.models_drama import DramaEpisodeFragment, DramaFragmentAssetRef
from app.printfilm_studio.production_pipeline import (
    confirm_asset,
    create_storyboard_shot,
    update_shot_director_fields,
    upsert_asset,
)

PID = 7


# ------------------------------------------------------------------ A 介面替身（k01/a-contract @ 9a24c64 骨架）
class _A(BaseModel):
    model_config = ConfigDict(extra="ignore")  # pydantic 預設：未知欄位會被丟棄
    contract_version: str = "1.0"
    shot_id: str
    project_id: int
    director_mode: str  # A 為 6 值 Enum；此處以集合檢查
    revision: int


A_MODES = {"motion_comic", "live_action_drama", "music_video", "social_short", "talking_head", "commercial"}


def _a_accepts(contract: dict) -> None:
    m = _A.model_validate(contract)
    assert m.director_mode in A_MODES


# ------------------------------------------------------------------ production fixtures
def _canvas():
    return {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}


def _doc():
    doc, _, _ = upsert_asset(_canvas(), project_id=PID, asset_id="char-a", kind="character", name="A",
                             media_url="http://127.0.0.1:8000/static/a.png")
    doc, _ = confirm_asset(doc, project_id=PID, asset_id="char-a")
    return doc


def _fresh_shot():
    _, shot = create_storyboard_shot(_doc(), project_id=PID, shot_id="shot-1", order=1, title="t", prompt="p",
                                     asset_ids=["char-a"])
    return shot


def _directed_shot():
    doc, _ = create_storyboard_shot(_doc(), project_id=PID, shot_id="shot-2", order=2, title="開場", prompt="雨夜街口",
                                    asset_ids=["char-a"], camera="close_up", duration=6)
    _, shot = update_shot_director_fields(doc, project_id=PID, shot_id="shot-2", execution_mode="image",
                                          target_duration_sec=3.5, approval_status="approved")
    return shot


def _rich_shot():
    shot = _directed_shot()
    shot["previs"] = {  # production_pipeline.py:660-673
        "shot_id": "shot-2", "project_id": PID, "storyboard_revision": 1, "asset_revisions": {"char-a": 1},
        "artifact_path": "/x/previs.png", "artifact_url": "http://x/previs.png", "size_bytes": 10, "sha256": "a" * 64,
        "scene": {"camera": {"yaw": 0, "pitch": 0, "distance": 5, "fov": 40}, "objects": []},
        "stale": False, "stale_reason": "", "rendered_at": 1.5,
    }
    shot["video_task"] = {  # production_pipeline.py:136-147
        "task_id": "t1", "project_id": PID, "shot_id": "shot-2", "status": "pending", "previs_sha256": "a" * 64,
        "storyboard_revision": 1, "created_at": 1.0, "updated_at": 1.0, "error_type": "", "error_message": "",
    }
    shot["video_task_history"] = [{"task_id": "t0", "status": "failed"}]
    shot["previs_history"] = [{"sha256": "b" * 64}]
    shot["video_history"] = [{"url": "http://x/v0.mp4"}]
    shot["stale"], shot["stale_reason"] = True, "previs changed"
    return shot


# ------------------------------------------------------------------ production: 雙向
@pytest.mark.parametrize("make", [_fresh_shot, _directed_shot, _rich_shot], ids=["fresh", "directed", "rich"])
def test_production_roundtrip_is_identical(make):
    shot = make()
    before = copy.deepcopy(shot)
    contract = ad.production_to_contract(shot)
    assert shot == before  # 純函式
    _a_accepts(contract)
    assert ad.contract_to_production(contract) == before


def test_production_roundtrip_survives_json_serialisation():
    import json

    shot = _rich_shot()
    c = json.loads(json.dumps(ad.production_to_contract(shot)))
    assert ad.contract_to_production(c) == shot


def test_production_mapped_fields():
    shot = _directed_shot()
    c = ad.production_to_contract(shot)
    assert (c["shot_id"], c["project_id"], c["revision"]) == ("shot-2", PID, 1)
    assert c["duration"] == 3.5 and c["approval_state"] == "approved"
    assert c["generation_profile"] == {"execution_mode": "image"}
    assert c["camera"] == {"legacy_label": "close_up"}
    assert c["director_mode"] == "motion_comic" and c["extensions"]["director_mode_defaulted"] is True
    # 未映射欄位不得遺失
    assert c["extensions"]["production"]["title"] == "開場"
    assert c["extensions"]["production"]["duration"] == 6
    assert ad.production_to_contract(shot, director_mode="music_video")["director_mode"] == "music_video"


def test_production_has_no_lossy_fields_and_extensions_cover_every_unmapped_key():
    assert ad.PRODUCTION_LOSSY == {}
    shot = _rich_shot()
    c = ad.production_to_contract(shot)
    assert c["extensions"]["lossy"] == []
    assert set(c["extensions"]["production"]) == set(shot) - ad.PRODUCTION_MAPPED_KEYS


def test_contract_only_fields_roundtrip_without_loss():
    """contract 有、production 沒有的欄位（11 個 MISSING 欄位等）經 production 往返不遺失。"""
    shot = _directed_shot()
    c = ad.production_to_contract(shot, director_mode="music_video")
    c.update({
        "fps": 24, "start_frame": 0, "end_frame": 120, "lens": {"focal": 35}, "lighting": {"key": "warm"},
        "performance": {"speed": "fast"}, "emotion": "sad", "pose_refs": ["p1"], "depth_refs": ["d1"],
        "qa_requirements": {"must": "lipsync"}, "locked_fields": ["shot_id"], "contract_version": "1.1",
    })
    c["camera"]["shot_size"] = "CU"
    c["generation_profile"]["model"] = "wan2.1"
    stored = ad.contract_to_production(c)
    assert stored["execution_mode"] == "image" and stored["camera"] == "close_up"  # 原生欄位仍是原生型別
    assert set(stored["director_core"]) >= {"fps", "lens", "lighting", "camera", "generation_profile", "director_mode"}
    back = ad.production_to_contract(stored)
    for k in ("fps", "start_frame", "end_frame", "lens", "lighting", "performance", "emotion", "pose_refs",
              "depth_refs", "qa_requirements", "locked_fields", "contract_version", "director_mode"):
        assert back[k] == c[k], k
    assert back["camera"] == c["camera"] and back["generation_profile"] == c["generation_profile"]


def test_contract_edit_flows_back_to_production():
    c = ad.production_to_contract(_directed_shot())
    c["revision"] = 4
    c["duration"] = 9.0
    c["approval_state"] = "retake_requested"
    out = ad.contract_to_production(c)
    assert (out["revision"], out["target_duration_sec"], out["approval_status"]) == (4, 9.0, "retake_requested")


@pytest.mark.parametrize("bad", [{}, {"shot_id": "s", "project_id": 1}, {"shot_id": "s", "project_id": "1", "revision": 1}])
def test_production_rejects_bad_input(bad):
    with pytest.raises(ad.AdapterError):
        ad.production_to_contract(bad)
    with pytest.raises(ad.AdapterError):
        ad.contract_to_production(bad)
    with pytest.raises(ad.AdapterError):
        ad.production_to_contract("nope")  # type: ignore[arg-type]


# ------------------------------------------------------------------ legacy ids
def test_legacy_id_wrap_is_stable_and_reversible():
    assert ad.legacy_id("shots", 12) == "legacy:shots:12"
    assert ad.legacy_id("shots", 12) == ad.legacy_id("shots", 12)
    assert ad.parse_legacy_id("legacy:shots:12") == ("shots", 12)
    for bad in (-1, True, "3", 1.0):
        with pytest.raises(ad.AdapterError):
            ad.legacy_id("shots", bad)  # type: ignore[arg-type]
    with pytest.raises(ad.AdapterError):
        ad.legacy_id("sh ots", 1)
    with pytest.raises(ad.AdapterError):
        ad.parse_legacy_id("shot_" + "a" * 32)


# ------------------------------------------------------------------ legacy shots
def _legacy_shot() -> Shot:
    # 每個欄位皆依 models.py:158-179 明確填值（transient ORM 物件不會套 Column default）
    return Shot(
        id=41, project_id=3, shot_no=2, duration=4.5, narration="這是旁白", overlay_title="標題", overlay_subtitle="副標",
        img_prompt="a cat", video_prompt="cat runs", segment_script="@4 cat", camera="slow pan", bgm_mood="calm",
        image_url="http://i/1.png", image_ark_url="http://ark/1.png", video_url="http://v/1.mp4",
        last_frame_url="http://i/last.png", audio_url="http://a/1.mp3", video_skip_reason="privacy",
        status="video_ready", version=3,
    )


def test_legacy_shot_columns_guard_against_schema_drift():
    cols = {c.name for c in Shot.__table__.columns}
    assert set(ad.LEGACY_SHOT_COLUMNS) == cols
    assert cols == set(ad.LEGACY_SHOT_MAPPED) | set(ad.LEGACY_SHOT_LOSSY)  # 每欄必有歸屬，不得默默丟棄


def test_legacy_shot_conversion():
    row = _legacy_shot()
    c = ad.legacy_shot_to_contract(row)
    _a_accepts(c)
    assert c["shot_id"] == "legacy:shots:41" and ad.parse_legacy_id(c["shot_id"]) == ("shots", 41)
    assert (c["project_id"], c["revision"], c["duration"]) == (3, 3, 4.5)
    assert c["camera"] == {"legacy_label": "slow pan"}
    assert c["dialogue"] == "這是旁白" and c["start_frame_ref"] == "http://i/1.png"
    assert c["end_frame_ref"] == "http://i/last.png" and c["audio_refs"] == ["http://a/1.mp3"]
    assert c["director_mode"] == "social_short"
    assert ad.legacy_shot_to_contract(row, director_mode="commercial")["director_mode"] == "commercial"


def test_legacy_shot_lossy_set_is_locked_and_values_preserved():
    assert set(ad.LEGACY_SHOT_LOSSY) == {
        "shot_no", "overlay_title", "overlay_subtitle", "img_prompt", "video_prompt", "segment_script",
        "bgm_mood", "image_ark_url", "video_url", "video_skip_reason", "status",
    }
    row = _legacy_shot()
    c = ad.legacy_shot_to_contract(row)
    ext = c["extensions"]
    assert set(ext["lossy"]) == set(ad.LEGACY_SHOT_LOSSY)
    for f in ad.LEGACY_SHOT_LOSSY:  # 不得默默丟棄
        assert ext["legacy_shot"][f] == getattr(row, f), f
    assert ext["narration"] == row.narration
    assert not (set(ad.LEGACY_SHOT_LOSSY) & set(c))  # LOSSY 欄位不出現在 contract 頂層


def test_legacy_shot_is_read_only_and_handles_nulls():
    row = _legacy_shot()
    snap = {c.name: getattr(row, c.name) for c in Shot.__table__.columns}
    ad.legacy_shot_to_contract(row)
    assert snap == {c.name: getattr(row, c.name) for c in Shot.__table__.columns}
    sparse = Shot(id=1, project_id=1, shot_no=1, duration=4.0, narration="", camera="slow pan", version=1,
                  image_url=None, image_ark_url=None, video_url=None, last_frame_url=None, audio_url=None,
                  video_skip_reason=None, status="pending")
    c = ad.legacy_shot_to_contract(sparse)
    for k in ("dialogue", "start_frame_ref", "end_frame_ref", "audio_refs"):
        assert k not in c
    assert "image_ark_url" not in c["extensions"]["lossy"]
    _a_accepts(c)
    assert ad.legacy_shot_to_contract({"id": 5, "project_id": 2})["revision"] == 1  # dict 輸入
    with pytest.raises(ad.AdapterError):
        ad.legacy_shot_to_contract({"project_id": 2})


# ------------------------------------------------------------------ drama fragment
def _fragment() -> DramaEpisodeFragment:
    f = DramaEpisodeFragment(
        id=9, episode_id=4, sort_order=2, content="主角走進雨中", cover="http://c/9.png", video="http://v/9.mp4",
        duration_sec=6, params={"seed": 1, "style": "anime"},
        created_at=datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc),
        updated_at=datetime(2026, 12, 2, 9, 30, 15, 123456, tzinfo=timezone.utc),
    )
    f.asset_references = [DramaFragmentAssetRef(asset_id=a) for a in (11, 12, 13, 14, 15)]
    return f


TYPES = {11: "character", 12: "prop", 13: "scene", 14: "scene"}  # 15 未分類


def test_fragment_columns_guard_against_schema_drift():
    cols = {c.name for c in DramaEpisodeFragment.__table__.columns}
    assert set(ad.FRAGMENT_COLUMNS) == cols
    assert cols == (set(ad.FRAGMENT_MAPPED) | set(ad.FRAGMENT_LOSSY)) - {"asset_references"}


def test_fragment_conversion_and_asset_routing():
    c = ad.fragment_to_contract(_fragment(), project_id=2, asset_types=TYPES)
    _a_accepts(c)
    assert c["shot_id"] == "legacy:drama_episode_fragments:9"
    assert (c["project_id"], c["episode_id"], c["revision"], c["duration"]) == (2, 4, 0, 6.0)
    assert c["director_mode"] == "motion_comic"
    assert c["character_refs"] == ["legacy:drama_assets:11"] and c["prop_refs"] == ["legacy:drama_assets:12"]
    assert c["scene_ref"] == "legacy:drama_assets:13"
    ext = c["extensions"]
    assert ext["extra_scene_refs"] == ["legacy:drama_assets:14"]   # 多個 scene 只取第一個 → 其餘保留
    assert ext["unclassified_asset_ids"] == [15]                   # 不猜類型
    assert ext["revision_synthesized"] is True


def test_fragment_lossy_set_is_locked_and_values_preserved():
    assert set(ad.FRAGMENT_LOSSY) == {"sort_order", "content", "cover", "video", "params", "created_at", "updated_at"}
    row = _fragment()
    c = ad.fragment_to_contract(row, project_id=2, asset_types=TYPES)
    kept = c["extensions"]["drama_fragment"]
    assert set(c["extensions"]["lossy"]) == set(ad.FRAGMENT_LOSSY)
    assert kept["content"] == row.content and kept["params"] == row.params and kept["sort_order"] == 2
    assert kept["cover"] == row.cover and kept["video"] == row.video
    assert datetime.fromisoformat(kept["updated_at"]) == row.updated_at  # datetime → ISO 可還原（含微秒/時區）
    assert datetime.fromisoformat(kept["created_at"]) == row.created_at


def test_fragment_overrides_nulls_and_read_only():
    row = _fragment()
    before = (row.content, list(row.params.items()), len(row.asset_references))
    c = ad.fragment_to_contract(row, project_id=2, asset_ids=[11], asset_types={11: "character"})
    assert c["character_refs"] == ["legacy:drama_assets:11"] and "prop_refs" not in c
    assert before == (row.content, list(row.params.items()), len(row.asset_references))

    bare = DramaEpisodeFragment(id=1, episode_id=1, sort_order=0, content="", cover="", video="",
                                duration_sec=None, params=None)
    c2 = ad.fragment_to_contract(bare, project_id=1)
    assert "duration" not in c2 and "character_refs" not in c2 and "scene_ref" not in c2
    assert "params" not in c2["extensions"]["drama_fragment"]
    _a_accepts(c2)
    with pytest.raises(ad.AdapterError):
        ad.fragment_to_contract(bare, project_id="1")  # type: ignore[arg-type]
    with pytest.raises(ad.AdapterError):
        ad.fragment_to_contract({}, project_id=1)


# ------------------------------------------------------------------ 六模式（同一 adapter 輸出皆可被 A 骨架接受）
@pytest.mark.parametrize("mode", sorted(A_MODES))
def test_all_six_modes_accepted_by_a_skeleton(mode):
    _a_accepts(ad.production_to_contract(_fresh_shot(), director_mode=mode))
    _a_accepts(ad.legacy_shot_to_contract(_legacy_shot(), director_mode=mode))
    _a_accepts(ad.fragment_to_contract(_fragment(), project_id=1, director_mode=mode))


def test_adapters_module_has_no_db_or_orm_dependency():
    """Adapter 只處理 dict／duck-typed 物件：不得 import ORM 或 DB（不 ALTER、不連線）。"""
    import inspect

    src = inspect.getsource(ad)
    for banned in ("sqlalchemy", "app.models", "app.database", "AsyncSession", "ALTER TABLE"):
        assert banned not in src.replace("``", "").split('"""', 2)[2], banned
