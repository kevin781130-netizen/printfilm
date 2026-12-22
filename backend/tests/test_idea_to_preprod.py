# -*- coding: utf-8 -*-
"""FP180-A5｜idea_to_preprod CPU 測試（假 LLM，不呼叫外部服務；純 stdlib＋pytest）。

覆蓋：正常／缺欄位／總長不足（gap fail-closed 不截斷）／格式切換（vertical_ad
锁定 9:16）／畸形 LLM 输出／既有模型寫入（DramaScript/Episode/Fragment/Asset）。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models_drama import (Base, DramaAsset, DramaEpisode,
                              DramaEpisodeFragment, DramaProject, DramaScript)
from app.services.idea_to_preprod import (
    FORMATS,
    MAX_ORDER,
    MAX_TARGET,
    MAX_TOTAL_SEC,
    MIN_TOTAL_SEC,
    IdeaToPreprodError,
    plan_from_idea,
    write_plan_to_project,
    write_plan_to_project_async,
)


def _fake_llm(n_shots: int = 7, per_sec: int = 26, *, mutate=None):
    """假 LLM：回傳結構化合規輸出（Σ=26×n_shots）。mutate 用于缺陷构造。"""
    def llm(payload: dict):
        result = {
            "title": "測試構想",
            "characters": [
                {"name": "主角甲", "role": "protagonist",
                 "voice_requirement": "温暖男声"},
                {"name": "主角乙", "role": "deuteragonist"},
            ],
            "scenes": [
                {"name": "場景一", "description": "城市清晨"},
                {"name": "場景二", "description": "屋頂黃昏"},
            ],
            "shots": [
                {"order": i + 1, "duration_sec": per_sec,
                 "dialogue": f"對白 {i + 1}",
                 "audio_requirement": "環境音" if i % 2 == 0 else ""}
                for i in range(n_shots)
            ],
        }
        if mutate:
            mutate(result, payload)
        return result
    return llm


class FakeSession:
    def __init__(self):
        self.added: list = []

    def add(self, obj):
        self.added.append(obj)


def _project():
    p = DramaProject(title="FP180-A5 測試專案")
    p.id = 1
    return p


# ---------- 正常路径 ----------

def test_plan_ok_meets_target():
    res = plan_from_idea(idea="一個少年在屋頂追夢的故事", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))  # Σ=182
    assert res["status"] == "ok"
    assert res["total_sec"] == 182
    assert res["plan"]["format"] == "short_drama"
    orders = [s["order"] for s in res["plan"]["shots"]]
    assert orders == sorted(orders)


def test_plan_default_target_is_181():
    res = plan_from_idea(idea="x" * 8, format="mv", llm=_fake_llm(7, 26))
    assert res["target_total_sec"] == MIN_TOTAL_SEC == 181
    assert res["status"] == "ok"


def test_plan_boundary_exactly_181_ok():
    res = plan_from_idea(idea="邊界測試", format="animation",
                         llm=_fake_llm(n_shots=181, per_sec=1))
    assert res["status"] == "ok"
    assert res["total_sec"] == 181


# ---------- 總長不足：gap fail-closed，不靜默截斷 ----------

def test_plan_gap_returns_missing_sec():
    res = plan_from_idea(idea="總長不足", format="short_drama",
                         llm=_fake_llm(n_shots=4, per_sec=25))  # Σ=100
    assert res["status"] == "gap"
    assert res["gap_sec"] == 81
    assert res["target_total_sec"] == 181
    assert res["total_sec"] == 100


def test_plan_gap_does_not_truncate_shots():
    res = plan_from_idea(idea="不截斷", format="mv",
                         llm=_fake_llm(n_shots=4, per_sec=25))
    # 缺口回傳但 plan 内鏡數完整保留（不靜默丢弃镜头）
    assert len(res["plan"]["shots"]) == 4


# ---------- 缺欄位／畸形輸出 fail-closed ----------

def test_missing_shot_duration_rejected():
    def mutate(result, payload):
        del result["shots"][0]["duration_sec"]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="缺欄位", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    # 缺 duration_sec → None → _strict_int 拒（INVALID_INT；fail-closed 精确码）
    assert ctx.value.code == "INVALID_INT"


def test_missing_character_name_rejected():
    def mutate(result, payload):
        del result["characters"][0]["name"]
    with pytest.raises(IdeaToPreprodError):
        plan_from_idea(idea="缺名", format="short_drama",
                       llm=_fake_llm(mutate=mutate))


def test_shots_not_list_rejected():
    def mutate(result, payload):
        result["shots"] = "not-a-list"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="型別錯", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "SCHEMA_TYPE"


def test_bool_duration_rejected():
    def mutate(result, payload):
        result["shots"][0]["duration_sec"] = True
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="bool 冒充", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "INVALID_INT"


def test_extra_top_level_keys_rejected():
    def mutate(result, payload):
        result["unexpected"] = 1
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="多餘欄位", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "SCHEMA_EXTRA_KEYS"


def test_duplicate_shot_order_rejected():
    def mutate(result, payload):
        result["shots"][1]["order"] = result["shots"][0]["order"]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="order 重複", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "DUPLICATE_SHOT_ORDER"


def test_llm_non_dict_rejected():
    for bad in (None, "json", [1, 2], 42):
        with pytest.raises(IdeaToPreprodError) as ctx:
            plan_from_idea(idea="bad llm", format="short_drama",
                           llm=lambda payload, b=bad: b)
        assert ctx.value.code == "LLM_INVALID_OUTPUT"


def test_llm_non_callable_rejected():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="no llm", format="short_drama", llm="not-callable")
    assert ctx.value.code == "LLM_REQUIRED"


# ---------- 輸入驗證／格式切換 ----------

def test_idea_invalid_rejected():
    for bad in ("", "   ", "含\u200b零寬", None, 42):
        with pytest.raises(IdeaToPreprodError):
            plan_from_idea(idea=bad, format="short_drama", llm=_fake_llm())


def test_format_whitelist_enforced():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="bad format", format="tiktok", llm=_fake_llm())
    assert ctx.value.code == "FORMAT_UNSUPPORTED"
    for fmt in FORMATS:  # 五格式全可接受
        res = plan_from_idea(idea="格式巡禮", format=fmt, llm=_fake_llm(7, 26))
        assert res["plan"]["format"] == fmt


def test_target_below_min_rejected():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="太短", format="short_drama", target_total_sec=180,
                       llm=_fake_llm())
    assert ctx.value.code == "TARGET_BELOW_MIN"


def test_vertical_ad_locked_aspect():
    # 锁定 9:16：shot 带 16:9 → 拒；9:16 → 过
    def mutate_169(result, payload):
        result["shots"][0]["aspect_ratio"] = "16:9"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="直式广告", format="vertical_ad",
                       llm=_fake_llm(mutate=mutate_169))
    assert ctx.value.code == "ASPECT_LOCKED"
    res = plan_from_idea(idea="直式广告", format="vertical_ad",
                         llm=_fake_llm(7, 26))
    assert res["plan"]["aspect_ratio"] == "9:16"


def test_invalid_aspect_rejected():
    def mutate(result, payload):
        result["shots"][0]["aspect_ratio"] = "4:3x"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="非法畫幅", format="mv", llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "INVALID_ASPECT"


# ---------- 既有模型寫入（同一專案，不建重複模型） ----------

def test_write_plan_uses_existing_models():
    res = plan_from_idea(idea="寫入測試", format="short_drama",
                         llm=_fake_llm(7, 26))
    assert res["status"] == "ok"
    project = _project()
    session = FakeSession()
    out = write_plan_to_project(project, res["plan"], session=session,
                                source="一句構想：追夢少年")
    # 型別断言：全為既有 models_drama 模型（無新模型）
    assert isinstance(out["script"], DramaScript)
    assert isinstance(out["episode"], DramaEpisode)
    assert all(isinstance(f, DramaEpisodeFragment) for f in out["fragments"])
    assert all(isinstance(a, DramaAsset) for a in out["assets"])
    # sort_order 连号；duration_sec 落档；content 可解析且含对白/声音需求
    orders = [f.sort_order for f in out["fragments"]]
    assert orders == list(range(len(res["plan"]["shots"])))
    for f, shot in zip(out["fragments"], res["plan"]["shots"]):
        assert f.duration_sec == shot["duration_sec"]
        parsed = json.loads(f.content)
        assert parsed["order"] == shot["order"]
        assert f.params["dialogue"] == shot["dialogue"]
        assert f.params["audio_requirement"] == shot["audio_requirement"]
    # 角色资产
    assert len(out["assets"]) == len(res["plan"]["characters"])
    assert all(a.type == "character" for a in out["assets"])
    # script episode_content 承载完整 plan
    assert out["script"].episode_content["format"] == "short_drama"
    assert out["total_sec"] == 182
    # 所有物件均经 session.add（假 session 收齐）
    assert len(session.added) == 1 + 1 + len(out["fragments"]) + len(out["assets"])


def test_write_plan_empty_shots_rejected():
    project = _project()
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(project, {"format": "mv", "shots": []},
                              session=FakeSession())
    assert ctx.value.code == "INVALID_PLAN"


def test_write_plan_invalid_plan_rejected():
    with pytest.raises(IdeaToPreprodError):
        write_plan_to_project(_project(), "not-a-plan", session=FakeSession())


# ---------------------------------------------------------------------------
# FP180-A5-FIX1（只追加）：F1 上限、F2 寫入重驗、F3 asset_type、F4 冪等、F5 project.id
# ---------------------------------------------------------------------------


def test_f1_shot_count_cap_rejects_50000():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="超量鏡頭", format="short_drama",
                       llm=_fake_llm(n_shots=50_000, per_sec=1))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_f1_single_shot_duration_cap_rejects_1e9():
    def _mutate(result, payload):
        result["shots"] = [{"order": 1, "duration_sec": 10**9, "dialogue": "",
                            "audio_requirement": "", "aspect_ratio": "16:9"}]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="超長單鏡", format="short_drama",
                       llm=_fake_llm(n_shots=1, per_sec=1, mutate=_mutate))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_f1_character_cap_rejects_20000():
    def _mutate(result, payload):
        result["characters"] = [{"name": f"角色{i}", "role": "", "voice_requirement": ""}
                                for i in range(20_000)]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="超量角色", format="mv",
                       llm=_fake_llm(n_shots=1, per_sec=181, mutate=_mutate))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_f1_string_len_cap_rejects_2m_dialogue():
    def _mutate(result, payload):
        result["shots"][0]["dialogue"] = "爆" * 2_000_000
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="超長對白", format="mv",
                       llm=_fake_llm(n_shots=1, per_sec=181, mutate=_mutate))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_f1_nesting_depth_cap_rejects():
    def _mutate(result, payload):
        deep = result["shots"][0]
        for _ in range(12):
            deep = {"a": deep}
        result["shots"][0] = deep
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="深巢狀", format="mv",
                       llm=_fake_llm(n_shots=1, per_sec=181, mutate=_mutate))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_f2_write_rejects_gap_plan_below_181_with_gap_sec():
    res = plan_from_idea(idea="缺口", format="short_drama",
                         llm=_fake_llm(n_shots=4, per_sec=25))  # Σ=100，gap
    assert res["status"] == "gap"
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), res["plan"], session=FakeSession())
    assert ctx.value.code == "PLAN_NOT_READY"
    assert "81" in str(ctx.value)  # 缺口秒數 181-100


def test_f2_write_rejects_duplicate_order_not_silently_reindexed():
    res = plan_from_idea(idea="重複 order", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    plan = res["plan"]
    plan["shots"][1]["order"] = plan["shots"][0]["order"]  # 手寫計畫注入重複
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), plan, session=FakeSession())
    assert ctx.value.code == "DUPLICATE_SHOT_ORDER"


def test_f2_write_rejects_vertical_ad_with_16_9_shot():
    res = plan_from_idea(idea="畫幅鎖", format="vertical_ad",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    plan = res["plan"]
    plan["shots"][0]["aspect_ratio"] = "16:9"  # 手寫計畫違反 9:16 鎖
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), plan, session=FakeSession())
    assert ctx.value.code == "ASPECT_LOCKED"


def test_f2_write_rejects_non_whitelisted_format():
    res = plan_from_idea(idea="格式", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    plan = res["plan"]
    plan["format"] = "hologram"
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), plan, session=FakeSession())
    assert ctx.value.code == "INVALID_PLAN"


def test_f3_character_asset_type_is_image():
    res = plan_from_idea(idea="角色資產", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    session = FakeSession()
    out = write_plan_to_project(_project(), res["plan"], session=session)
    assets = [o for o in session.added if isinstance(o, DramaAsset)]
    assert assets
    assert all(a.type == "character" for a in assets)
    assert all(a.asset_type == "image" for a in assets)  # 媒體種類依既有慣例
    assert len(assets) == len(res["plan"]["characters"])
    assert out["total_sec"] == res["total_sec"]


def test_f4_second_write_same_project_returns_already_exists():
    res = plan_from_idea(idea="冪等", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    project = _project()
    session = FakeSession()
    write_plan_to_project(project, res["plan"], session=session)
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(project, res["plan"], session=session)
    assert ctx.value.code == "PREPROD_PLAN_ALREADY_EXISTS"


def test_f5_real_session_rejects_unpersisted_project():
    res = plan_from_idea(idea="未持久化", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    project = DramaProject(title="未持久化專案")  # id=None
    assert project.id is None

    class _RealishSession:
        def add(self, obj):
            raise AssertionError("未持久化專案不得進入 add")

        def execute(self, *_a, **_k):  # 模擬真實 session 能力面
            raise AssertionError("不應走到查詢")

    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(project, res["plan"], session=_RealishSession())
    assert ctx.value.code == "PLAN_REQUIRES_PERSISTED_PROJECT"


def test_f2_write_ok_plan_still_passes_after_revalidation():
    res = plan_from_idea(idea="合規寫入", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))
    out = write_plan_to_project(_project(), res["plan"], session=FakeSession())
    assert out["total_sec"] == 182
    assert len(out["fragments"]) == 7


# ---------------------------------------------------------------------------
# FIX2（B-A/B-B/R2）：async 實庫（aiosqlite）、零 add 驗證、R2 上限
# ---------------------------------------------------------------------------

@pytest.fixture
async def async_db():
    """aiosqlite 記憶體庫（StaticPool 單一連線）— 沿用專案 async 測試慣例。"""
    # 用真實 users/teams 模型（避免與 app.models_teams 後續定義衝突）
    import app.models  # noqa: F401
    import app.models_teams  # noqa: F401
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


async def _seed_project(session, name="async-proj"):
    project = DramaProject(title=name, user_id=1, team_id=1)
    session.add(project)
    await session.commit()
    return project


def _base_plan(n=7, per=26):
    return plan_from_idea(idea="base", format="mv", llm=_fake_llm(n, per))["plan"]


class _CountingSession:
    def __init__(self):
        self.adds = 0
        self.executes = 0

    def add(self, obj):
        self.adds += 1

    def execute(self, *args, **kwargs):
        self.executes += 1
        raise AssertionError("驗證失敗時不應查詢 session")


class _CountingAsyncSession:
    def __init__(self):
        self.adds = 0
        self.executes = 0

    async def add(self, obj):
        self.adds += 1

    async def execute(self, *args, **kwargs):
        self.executes += 1
        raise AssertionError("驗證失敗時不應查詢 session")

    async def flush(self):
        pass

    async def commit(self):
        pass


async def test_async_f4_second_write_raises_single_script(async_db):
    project = await _seed_project(async_db)
    plan = _base_plan()
    out = await write_plan_to_project_async(project, plan, session=async_db)
    assert out["total_sec"] == 182
    assert len(out["fragments"]) == 7
    with pytest.raises(IdeaToPreprodError) as ctx:
        await write_plan_to_project_async(project, plan, session=async_db)
    assert ctx.value.code == "PREPROD_PLAN_ALREADY_EXISTS"
    scripts = (await async_db.execute(
        select(DramaScript).where(DramaScript.project_id == project.id))
    ).scalars().all()
    assert len(scripts) == 1


async def test_async_f5_unpersisted_project_rejected(async_db):
    project = DramaProject(title="nopersist", user_id=1, team_id=1)  # id=None
    assert project.id is None
    with pytest.raises(IdeaToPreprodError) as ctx:
        await write_plan_to_project_async(project, _base_plan(), session=async_db)
    assert ctx.value.code == "PLAN_REQUIRES_PERSISTED_PROJECT"
    scripts = (await async_db.execute(select(DramaScript))).scalars().all()
    assert scripts == []


async def test_sync_wrapper_rejects_async_session_typeerror(async_db):
    # B-A：不再 AttributeError；明確 TypeError 提示 async 入口
    with pytest.raises(TypeError):
        write_plan_to_project(_project(), _base_plan(), session=async_db)


@pytest.mark.parametrize("mutate, code", [
    (lambda p: p["characters"].__setitem__(0, None), "SCHEMA_TYPE"),
    (lambda p: p.__setitem__("characters", 5), "SCHEMA_TYPE"),
    (lambda p: p.__setitem__(
        "shots", [{"order": i + 1, "duration_sec": 1} for i in range(100_000)]),
        "LIMIT_EXCEEDED"),
    (lambda p: p["shots"][0].__setitem__("dialogue", "x" * 2_000_000),
     "LIMIT_EXCEEDED"),
    (lambda p: p["shots"][0].__setitem__("dialogue", "a\u200bb"), "INVALID_FIELD"),
    (lambda p: p["shots"][0].__setitem__("dialogue", object()), "INVALID_FIELD"),
    (lambda p: p.__setitem__("unexpected", 1), "SCHEMA_EXTRA_KEYS"),
    (lambda p: p.pop("scenes"), "SCHEMA_MISSING_KEY"),
])
def test_write_validates_before_any_add(mutate, code):
    session = _CountingSession()
    plan = _base_plan()
    mutate(plan)
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), plan, session=session)
    assert ctx.value.code == code
    assert session.adds == 0
    assert session.executes == 0


async def test_async_write_validates_before_any_add():
    session = _CountingAsyncSession()
    plan = _base_plan()
    plan["shots"][0]["dialogue"] = "x" * 2_000_000
    with pytest.raises(IdeaToPreprodError) as ctx:
        await write_plan_to_project_async(_project(), plan, session=session)
    assert ctx.value.code == "LIMIT_EXCEEDED"
    assert session.adds == 0
    assert session.executes == 0


def test_r2_max_target_rejected():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="x", format="mv", target_total_sec=MAX_TARGET + 1,
                       llm=_fake_llm())
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_r2_max_order_rejected_on_write():
    plan = _base_plan(1, 181)
    plan["shots"][0]["order"] = MAX_ORDER + 1
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(_project(), plan, session=FakeSession())
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_r2_max_total_rejected_plan_and_write_zero_add():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="x", format="mv", llm=_fake_llm(4, 3600))  # 14400 > 10800
    assert ctx.value.code == "LIMIT_EXCEEDED"
    session = _CountingSession()
    with pytest.raises(IdeaToPreprodError) as ctx2:
        write_plan_to_project(_project(), _base_plan(4, 3600), session=session)
    assert ctx2.value.code == "LIMIT_EXCEEDED"
    assert session.adds == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])