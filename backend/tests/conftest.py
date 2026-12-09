"""计费/管理端集成测试：PostgreSQL + 开启 billing。

安全约定：集成测试永不直连业务库。db_session 自动把 DATABASE_URL 的库名
派生为 ``<库名>_test``（如 printfilm → printfilm_test），不存在则自动创建；
已指向含 "test" 的库时原样使用（CI 可直接注入测试库 URL）。
每个用例仍跑在外层事务回滚里，测试数据不落库。
"""
from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import get_settings
from app.database import Base
from app.models import User
from app.models_tasks import TaskRun


@pytest.fixture(autouse=True)
def isolate_direct_llm_launch(monkeypatch):
    """普通测试不启动真实模型后台调用；执行生命周期用例显式替换此入口。"""
    from unittest.mock import Mock
    monkeypatch.setattr("app.services.tasks.direct.launch_direct_task", Mock())

@pytest.fixture(autouse=True)
def resolve_ffmpeg_from_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置的 ffmpeg_path 在本机不存在时回落到 PATH 里的 ffmpeg，避免真实 FFmpeg 用例因安装位置不同而失败。"""
    import os
    import shutil

    settings = get_settings()
    configured = (getattr(settings, "ffmpeg_path", "") or "").strip()
    if configured and not (os.path.isfile(configured) or shutil.which(configured)):
        found = shutil.which("ffmpeg")
        if found:
            monkeypatch.setattr(settings, "ffmpeg_path", found)


@pytest.fixture(autouse=True)
def restore_media_strategy_registry():
    """默认媒体策略注册表是进程级单例；LocalAI/本机视频用例会向其追加策略。

    每个用例结束后还原快照，避免“内置策略数量”等断言依赖用例执行顺序。
    """
    from app.services.media_models import registry as media_registry

    reg = media_registry._DEFAULT_REGISTRY
    saved = (dict(reg._strategies), dict(reg._aliases), dict(reg._dated_prefixes),
             dict(reg._adapters_by_id), dict(reg._adapters_by_architecture))
    yield
    reg._strategies, reg._aliases, reg._dated_prefixes = saved[0], saved[1], saved[2]
    reg._adapters_by_id, reg._adapters_by_architecture = saved[3], saved[4]


@pytest.fixture(autouse=True)
async def dispose_global_engine_after_test():
    """每个测试结束后释放全局 asyncpg 连接池。

    app.database.engine 是模块级单例，连接绑定在创建它的事件循环上；pytest-asyncio 每个测试一个新循环，
    Windows Proactor 循环关闭后池里残留的连接会在下一个测试 ping 时报
    ``'NoneType' object has no attribute 'send'``（与执行顺序相关的随机失败）。
    在连接所属的循环仍存活的 teardown 阶段释放即可，无连接时是空操作。
    """
    yield
    from app.database import engine
    from app.wallet_cutover_middleware import _engine as barrier_engine

    # 写请求中间件另有一个独立的屏障连接池（wallet_cutover_middleware._engine），同样模块级
    await engine.dispose()
    await barrier_engine.dispose()


_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def _resolve_test_database_url(raw_url: str) -> tuple[str, str]:
    """业务库 URL → (测试库 URL, 测试库名)；库名非法时直接拒绝。"""
    parsed = make_url(raw_url)
    name = parsed.database or "postgres"
    if "test" in name:
        return raw_url, name
    test_name = f"{name}_test"
    if not _DB_NAME_RE.fullmatch(test_name):
        raise RuntimeError(f"拒绝在非法库名上创建测试库: {test_name!r}")
    return parsed.set(database=test_name).render_as_string(hide_password=False), test_name


async def _ensure_test_database(test_url: str, test_name: str) -> None:
    """连维护库 postgres 检查并创建测试库（AUTOCOMMIT，CREATE DATABASE 不能入事务）。"""
    maint_url = make_url(test_url).set(database="postgres").render_as_string(hide_password=False)
    engine = create_async_engine(maint_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": test_name},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{test_name}"'))
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def skip_tokenfree_pricing_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """单测不打 TokenFree 公开价目，避免预估被外网拖慢或改数。"""

    async def _empty(_settings=None):
        """返回空价目，预估走本地回退。"""
        return {}

    monkeypatch.setattr("app.services.tokenfree_pricing.ensure_official_rates", _empty)
    monkeypatch.setattr("app.services.billing.estimates.ensure_official_rates", _empty)

    async def _no_newapi_bills(_events):
        """单测不拉 New API 消费日志。"""
        return 0

    monkeypatch.setattr("app.services.billing.newapi_bill.apply_newapi_bills", _no_newapi_bills)
    from app.services.tokenfree_pricing import set_cached_rates

    set_cached_rates(None)


@pytest.fixture
def billing_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试环境强制开启计费，buffer=1 便于断言。"""
    settings = get_settings()
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "billing_estimate_buffer", 1.0)


@pytest_asyncio.fixture
async def db_session(billing_enabled: None) -> AsyncIterator[AsyncSession]:
    """每个用例外层事务回滚；session.commit 只提交 savepoint，不落库。"""
    # 注册全部 ORM 表
    import app.models  # noqa: F401
    import app.models_agent  # noqa: F401
    import app.models_drama  # noqa: F401
    import app.models_engines  # noqa: F401
    import app.models_settings  # noqa: F401
    import app.models_tasks  # noqa: F401
    import app.models_teams  # noqa: F401
    import app.models_team_billing  # noqa: F401
    import app.models_team_locks  # noqa: F401

    url = (get_settings().database_url or "").strip()
    if not url.startswith("postgresql"):
        raise RuntimeError("集成测试需要 PostgreSQL DATABASE_URL（postgresql+asyncpg://...）")

    # 强制隔离到独立测试库，杜绝污染/损坏开发库真实数据
    test_url, test_name = _resolve_test_database_url(url)
    await _ensure_test_database(test_url, test_name)

    engine = create_async_engine(test_url, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # 数字资产市场 App 增量结构与线上 app_bootstrap.verify_schema 同一路径（幂等）：
        # 充值回调、漫剧发布等入口会查询这些表，全新测试库不建就会 503/缺表。
        from app.marketplace.app_schema import acquire_schema_lock, apply_schema, legacy_marketplace_tables
        from app.marketplace.models import MarketBase
        from app.services.billing.wallet_schema import apply_schema as apply_wallet_schema

        await conn.run_sync(acquire_schema_lock)
        await conn.run_sync(lambda sync: MarketBase.metadata.create_all(sync, tables=legacy_marketplace_tables()))
        await conn.run_sync(apply_schema)
        await conn.run_sync(apply_wallet_schema)

    # 增量列直接复用 main._apply_schema_patches（权威清单，避免测试补丁与线上漂移）；
    # 该函数闭包 app.main.engine，临时指向测试 engine 后再还原。
    import app.main as main_module

    original_engine = main_module.engine
    main_module.engine = engine
    try:
        await main_module._apply_schema_patches()
    finally:
        main_module.engine = original_engine

    async with engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            await session.close()
            await outer.rollback()

    await engine.dispose()


async def make_user(
    db: AsyncSession,
    *,
    balance_fen: int = 100_000,
    frozen_fen: int = 0,
) -> User:
    """创建测试用户。"""
    user = User(
        email=f"billing-{uuid.uuid4().hex[:10]}@test.local",
        hashed_password="test",
        balance_fen=balance_fen,
        frozen_fen=frozen_fen,
    )
    db.add(user)
    await db.flush()
    return user


async def make_task(
    db: AsyncSession,
    user: User,
    *,
    domain: str = "studio",
    task_type: str = "tool_image",
    status: str = "pending",
    billing_status: str = "none",
    provider_task_id: str | None = None,
) -> TaskRun:
    """创建测试 TaskRun（无业务 FK）。"""
    task = TaskRun(
        domain=domain,
        task_type=task_type,
        status=status,
        requested_by=user.id,
        provider_task_id=provider_task_id,
        billing_status=billing_status,
        payload={},
    )
    db.add(task)
    await db.flush()
    return task
