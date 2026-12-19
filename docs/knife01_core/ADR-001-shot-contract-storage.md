# ADR-001 — Shot Contract 資料儲存位置

- Status: Accepted（KNIFE 01-E 整合者裁決）
- 日期：2026-12-19
- 對象：`backend/app/director_core/revisions.py`（`RevisionManager`）與 `backend/app/director_core/wiring.py`

## 背景

KNIFE 01 要求只做加法：不 ALTER 任何既有資料表、不做 migration、不破壞既有 API／MCP／models。三套 Shot 來源（production canvas document JSON、`shots` 舊表唯讀、`drama_episode_fragments` 唯讀）皆無需 schema 變更即可承載新的 contract 欄位（見 `DATA_COMPATIBILITY_REPORT.md`）。

## 決議

Revision 與 snapshot 資料**存放在 production canvas document 的 `director_core` 區段（JSON）**，不新增資料表、不 ALTER、不做 migration。

具體約束（皆已有測試鎖定）：

- 以 dict 文件實作 `RevisionManager`：`RevisionManager(document)` 綁定 `document["director_core"]`；`RevisionManager()`（無參數）使用空文件。
- 物件 ID 不因任何操作（含 restore）改變。
- 每次寫入（含 restore）revision +1，並記錄 history（actor、時間、欄位變更前後）。
- `apply_change(object_id, expected_revision, changes, *, actor)`：expected_revision 過期 → `RevisionConflict`（`code="REVISION_CONFLICT"`）；修改 `locked_fields` 內欄位 → `LockedFieldError`（`code="FIELD_LOCKED"`）。
- snapshot 上限 50 筆，超過丟棄最舊並留下紀錄。
- 整合接線（`wiring.py`）以空文件的 `RevisionManager()` 為預設 store。

## 考量與替代方案

| 選項 | 判定 |
|---|---|
| 存放在 production canvas document 的 `director_core` 區段 | **選用**（最低風險：無 schema 變更，JSON 無 schema 限制） |
| 新增獨立資料表 | 拒絕：需 migration／ALTER，違反「只做加法」原則 |
| 每物件單文件 | 拒絕：ID／revision 一致性與 snapshot 管理更複雜 |

## 後果

- 資料體積可能因 revision/history 增長（已設 snapshot 上限 50 筆）。
- 「量大需要獨立表」時，另開一刀並經用戶核准（不預設）。
- 本機無 PostgreSQL，以 fixture 驗證（PARTIAL，非 PASS）。
