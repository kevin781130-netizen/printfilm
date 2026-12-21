# KNIFE 11｜K01–K11 全線整合總覽

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`（KNIFE 10 結案 HEAD）。

## 共用核心介面總覽（K11 消費方视角）
| Knife | 模組 | K11 使用介面 | 状态 |
|---|---|---|---|
| K01 | STEPForge Trust Engine（独立倉） | —（K11 不消費；信任裁決属 Orca 控制平面） | 已結案 |
| K03 | `app.services.asset_registry.AssetRegistry` | `register`／`list`／`pin`（跨模式資產重用＋鎖定） | 实測沿用 |
| K08 | `app.services.continuity_engine.ContinuityEngine` | `run(scene=...)` 真串接（連戲警告轉 QaFinding 併入 K10 QaGate；P0 真阻斷）＋`ingest_external_warnings` | 实測沿用 |
| K09 | `mcp_command`／`agent_workflow` | —（權限层不另造；production wiring 属后续） | 已結案 |
| K10 | `qa_recovery.QaGate`／`EvidenceStore` | `evaluate`（P0 硬阻斷）＋`append`／`verify_chain`（證據留痕） | 实測沿用 |
| K11 | `director_modes`（本切片） | `ModeRegistry`／`UniversalDirectorPipeline` | 本交付 |

## 整合原則
- **單一核心、六模式共用**：绝不为单一模式复制引擎；模式差异全部收敛在 `ModeProfile` 資料契約。
- **零觸碰既有熱區**：`mcp_server.py`／`production_routes.py`／K01–K10 檔案零修改（`389cac95..HEAD` 全為新增檔）。
- **誠實邊界**：L1–L4 dry-run/stub；L5 `GATED NOT RUN`（PARTIAL PASS）；production wiring／跨進程信任边界／分散式调度屬后续（Orca 控制平面裁定）。

## 回滾
純新增切片；`git revert` 即回滾，不影響任何既有 Knife。
