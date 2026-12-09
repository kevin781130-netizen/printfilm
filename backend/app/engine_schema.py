"""本機模型引擎設定表的發布前建立與檢查（只新增資料表，不改既有資料）。

由 scripts/prepare_media_schema.py 在 DATABASE_BOOTSTRAP_ENABLED=false 的環境呼叫；
一般啟動時 init_db() 的 create_all 也會建立相同的表。
"""
from sqlalchemy import text

from app.media_schema import MediaSchemaNotReady


def engine_tables():
    """引擎設定表與模型狀態證據表（延遲匯入，避免載入腳本時就需要完整 ORM）。"""
    from app.models_engines import (
        EngineComputeSelectionRow,
        EngineModelProfileHistoryRow,
        ComfyWorkflowTemplateRow,
        EngineModelProfileRow,
        ModelStateEvidenceRow,
    )

    return [EngineModelProfileRow.__table__, EngineModelProfileHistoryRow.__table__, EngineComputeSelectionRow.__table__,
            ModelStateEvidenceRow.__table__, ComfyWorkflowTemplateRow.__table__]


async def apply_engine_schema(conn) -> None:
    """缺少時建立資料表（checkfirst），已存在則不動。"""
    for table in engine_tables():
        await conn.run_sync(lambda sync, t=table: t.create(sync, checkfirst=True))


async def assert_engine_schema_ready(conn) -> None:
    """只讀檢查：任一張表不存在就阻止發布。"""
    missing = []
    for table in engine_tables():
        # 表名只來自上方固定清單
        if await conn.scalar(text(f"SELECT to_regclass('{table.name}')")) is None:
            missing.append(table.name)
    if missing:
        raise MediaSchemaNotReady(missing)
