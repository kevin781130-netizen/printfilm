# CORE_API_CONTRACT（KNIFE 01-D）

Base `107808b1`；分支 `k01/d-core-api`。Router 前綴 `/api/director-core`（整合者在 `main.py` 加 `include_router(director_core.router, prefix="/api")`；本刀未動 `main.py`／`__init__.py`）。
所有端點需登入（`get_current_user`）。錯誤格式：`{"detail": {"code", "message", "details"}}`。

## 端點
| Method | Path | 說明 | 成功 | 錯誤 |
|---|---|---|---|---|
| GET | `/modules` | 16 引擎 → 既有模組／狀態(REUSE/EXTEND/MISSING)／能力／缺口；`engines` 唯讀聚合既有 `EngineRegistry` | 200 `{count, modules[], engines{}}` | — |
| POST | `/shots/validate` | body `{"shot": {...}}`，以 ShotContract 驗證，不寫入 | 200 `{valid, shot}` | 422 `VALIDATION_FAILED`；503 |
| POST | `/commands` | command envelope（見下） | 200 | 409／422／404／503 |
| GET | `/shots/{id}/history` | revision 歷史 | 200 `{shot_id, history[]}` | 404；503 |

## Command envelope
`command_id`(必填,≤128)、`task_id`、`target_object_id`(必填)、`expected_revision`(int≥0)、`operation`、`parameters`、`authorization`(僅記錄，實際 actor 取自登入使用者 `user:<id>`)、`execution_status`(回應固定為 `succeeded`)。額外欄位 → 422。
- `shot.read`：`expected_revision` 可選，給了且不符 → 409。
- `shot.update`：`parameters.changes`（非空物件）與 `expected_revision` 必填；先以 validator 驗證「套用後」完整 Shot，再呼叫 revision store 的 `apply_change`。
- 其他 operation → 422 `UNSUPPORTED_OPERATION`。
- 回應：`{command_id, task_id, target_object_id, operation, expected_revision, execution_status, replayed, result}`。

## 錯誤碼
| HTTP | code | 情境 |
|---|---|---|
| 409 | `REVISION_CONFLICT` | expected_revision 過期 |
| 409 | `FIELD_LOCKED` | 變更碰到 locked_fields |
| 409 | `IDEMPOTENCY_KEY_REUSED` | 同 command_id 但內容不同 |
| 422 | `VALIDATION_FAILED` / `INVALID_PARAMETERS` / `EXPECTED_REVISION_REQUIRED` / `UNSUPPORTED_OPERATION` | 驗證失敗；envelope 欄位錯誤為 FastAPI 預設 422 |
| 404 | `NOT_FOUND` | Shot 不存在 |
| 503 | `BACKEND_UNAVAILABLE` | K01-A／C 尚未接上（預設 wiring，不假裝成功） |

## Idempotency
同 `command_id` 成功後只執行一次，重送回首次結果並 `replayed=true`；失敗不記錄（可同 id 重試）。預設 store 為單程序記憶體（`IdempotencyStore` Protocol 可換共享 store）。同程序並發以 lock 序列化。

## 事件（`events.py`）
`emit(project_id, type, data)`／`subscribe(project_id)`／`unsubscribe`。預設 backend 包裝 `services/progress.py`，使用保留 channel key `-project_id`，payload 帶 `kind="director_core"` 且無頂層 `event`，避免被既有專案 SSE（`api/projects.py` project_events）轉發。`shot.update` 成功會發 `command.shot.update`。測試用 `InMemoryEventBackend`。

## 對 K01-A／K01-C 的對接點（Protocol，皆未 merge）
| 介面 | 位置 | 需要的行為 | 預期由誰提供 |
|---|---|---|---|
| `ShotValidator.validate(dict)->dict` | `dispatcher.py` | 失敗拋 `ValidationFailed`。預設 `_LazyContractValidator` 延後 import `app.director_core.contract.ShotContract`（A 的 9a24c64 骨架）；pydantic `ValidationError` 轉 422 | A |
| `ShotRevisionStore.get/apply_change/history` | `dispatcher.py` | `apply_change(object_id, expected_revision, changes, *, actor)`；過期或鎖定時拋帶 `code` ∈ {REVISION_CONFLICT, STALE_REVISION, FIELD_LOCKED, LOCKED, LOCKED_FIELD} 的例外，或類別名含 Conflict/Locked/Stale（`classify_store_error`） | C `revisions.py`（目前 `wt-k01-c` 僅有 `ids.py`，尚無 revisions） |
| 整合接線 | `api/director_core.py` `get_core_services()` | 預設 store 為 `_UnwiredStore`（503）；整合者以 `api._default = CoreServices(...)` 或 dependency override 接入真實 store | E |
| ID 規範 | — | 本刀不驗 ID 格式（`ids.py` 未接） | C |

## Project Context（`context.py`）
`get_project_context(project_id, *, db=None, builder=None, ...)` 回 `{project_id, memory}`；只呼叫 `build_memory_context`，結束 rollback，不寫入。本刀未提供對應 HTTP 端點（清單未列）。
