# DIRECTOR_CORE_SPEC（KNIFE 01-E 四刀整合）

- Base: `107808b1ef294764fc52698b26d7ffe370db9b30`
- 整合 branch：`k01/integration`（worktree `<FP_ROOT>/.work\wt-k01-int`）
- 合併順序：A（`k01/a-contract`）→ C（`k01/c-revisions`）→ B（`k01/b-adapters`）→ D（`k01/d-core-api`），各以 `--no-ff` 合併；僅 `__init__.py` 為空檔型衝突，以 A 版本為準。
- 本文件只描述整合結果；A/B/C/D 各自的規格見同目錄的 `CORE_API_CONTRACT.md`、`ADR-002-id-scheme.md`、`DATA_COMPATIBILITY_REPORT.md`、`SHOT_CONTRACT_SCHEMA.json`。

## 1. 原則

1. 只做加法：不 ALTER 任何既有資料表／路由／MCP 工具；不新增第三方套件；不碰 GPU；不修改既有 models/MCP/production 程式。
2. 整合結果集中在新模組 `backend/app/director_core/` 與最小掛載點（`main.py` 兩行、新增 `wiring.py`、`test_integration.py`）。

## 2. 元件與位置（相對 `backend/`）

| 模組 | 角色 | 重用/新增 |
|---|---|---|
| `app/director_core/contract.py` | A：Pydantic v2 `ShotContract`、六種 `DirectorMode`（`motion_comic`/`live_action_drama`/`music_video`/`social_short`/`talking_head`/`commercial`）、巢狀子模型 `Camera`/`Lens`/`Lighting`/`Performance`（`extra="allow"`）、`extensions: dict`、`locked_fields` 白名單驗證、`duration` 由 frame/fps 推導；`export_json_schema()` 產生 `SHOT_CONTRACT_SCHEMA.json` | A |
| `app/director_core/adapters.py` | B：三套舊 Shot（production canvas、舊 `shots` 表唯讀、drama fragments 唯讀）→ Contract；雙向只對 production，舊資料進 `extensions` 保留（LOSSY 已逐項標記） | B |
| `app/director_core/ids.py` | C：新 ID `<type>_<32hex>`（10 種 type），舊 int ID 以 `legacy:<table>:<id>` 包裝，雙向轉換 | C |
| `app/director_core/revisions.py` | C：`RevisionManager`（dict 文件內，section 為 `director_core`；revision 遞增、history、snapshot≤50、restore 算新 revision、locked_fields 拒寫、`add_dependency`/`get_dependents`） | C |
| `app/director_core/registry.py` | D：Module Registry，唯讀聚合 16 引擎（REUSE/EXTEND/MISSING） | D |
| `app/director_core/events.py` | D：`emit(project_id, type, data)`／`subscribe`／`unsubscribe`，沿用既有 Event Bus 底層 | D |
| `app/director_core/dispatcher.py` | D：command envelope（`command_id`、`target_object_id`、`expected_revision`、`operation`、`parameters`、`authorization`、`execution_status`）、idempotency（同 `command_id` 只執行一次，重送 `replayed=true`）、錯誤碼（409/422/404/503） | D |
| `app/director_core/context.py` | D：`get_project_context` 薄包裝 `build_memory_context`，結束 rollback | D |
| `app/api/director_core.py` | D：router（prefix `/director-core`）與 `CoreServices`；預設未接上時 store 為 `_UnwiredStore`、validator 為 `_LazyContractValidator`（503） | D |
| `app/director_core/wiring.py` | E（新增）：`build_core_services()` 以 C 的 `RevisionManager` 與 A 的 `ShotContract` 組裝 `api.CoreServices`；`install()` 設 `api._default`；**匯入本模組即執行 `install()`** | E |
| `backend/app/main.py` | E：只加兩行（`from app.api import director_core`、`app.include_router(director_core.router, prefix="/api")`） | E |

## 3. HTTP 端點（掛在 `/api` 後）

| Method | Path | 說明 |
|---|---|---|
| GET | `/api/director-core/modules` | 16 引擎 → 既有模組／狀態／能力／缺口 |
| POST | `/api/director-core/shots/validate` | body `{"shot": {...}}`，以 ShotContract 驗證，不寫入 |
| POST | `/api/director-core/commands` | command envelope；支援 `shot.read`、`shot.update`（含 expected_revision、locked_fields 保護） |
| GET | `/api/director-core/shots/{shot_id}/history` | revision 歷史 |

比對基線（`107808b1`）：僅新增上述 4 條 `/api/director-core/*` 路由，其餘逐條相同；MCP 工具列表兩側（40 支）完全一致。

## 4. 接線方式

`main.py` 的兩行只做 router 掛載；真實 store／validator 由 `wiring.py` 的 `install()` 注入 `api._default`（C `RevisionManager` + A `ShotContract` + D `CommandDispatcher`）。`wiring.py` 的匯入路徑目前由整合測試觸發（`import app.director_core.wiring`），`main.py` 白名單不允許額外 import。

## 5. 整合測試（`backend/tests/director_core/test_integration.py`，14 tests）

- production Shot 經 B adapter → contract 驗證（欄位完整保留）
- `shot.update` 經 D `POST /commands` 送出 → C revision 遞增
- 過期 expected_revision → 409 `REVISION_CONFLICT`；修改 locked 欄位 → 409 `FIELD_LOCKED`
- snapshot 後 restore（內容一致）
- 讀取 history（kind 含 create/change）
- 同一個 `command_id` 送兩次 → 第二次 `replayed=true`，revision 只 bump 一次
- 6 種 `director_mode` 全部通過 validate
- wiring 用真實 `RevisionManager`＋`ShotContract` 驗證器；invalid shot → `ValidationFailed`

## 6. 驗收（已實跑）

- `pytest tests/director_core` → 148 passed（exit 0）
- 整合測試檔 → 14 passed（exit 0）
- KNIFE 01.5 11 檔回歸 → 154 passed（exit 0）
- `import app.main` → exit 0
- 前端 `tsc -b` → 0 錯；`vite build` → exit 0（2747 modules, built in 608ms）
- VERA 報告：`<AI_ROOT>/tmp\k01int_vera_report.json`（TRUST_ROOT_UNVERIFIED）
- Evidence ledger：`<AI_ROOT>/orca-dispatch\evidence_ledger.jsonl`

## 7. 未驗項目 / 風險

- 本機無 PostgreSQL：舊資料讀取以真實欄位定義的 fixture 驗證，非真實 DB 資料（PARTIAL）。
- wiring 安裝入口為 `import app.director_core.wiring`；`main.py` 白名單僅允許兩行，故 production 啟動路徑未自動 import wiring（已由整合測試驗證安裝行為）。
- 文件位置：A→D 文件（`CORE_API_CONTRACT.md`、`ADR-002-id-scheme.md`、`DATA_COMPATIBILITY_REPORT.md`、`SHOT_CONTRACT_SCHEMA.json`）已收進 `docs/knife01_core/`。
