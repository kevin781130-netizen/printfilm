# KNIFE 02 劇本／分鏡來源追蹤契約

- 版本：1.1（與實作對齊；基於 `<AI_ROOT>/tmp\K02_STORY_CONTRACT_DOC.md` v1.0，差異見 §9）
- 實作基線：分支鏈 `k02/s1-core`（`fa6a4c3`）→ `k02/s2-dispatch-gate`（`e3ec785`）→ `k02/s3-routes-docs`
- 適用範圍：`production.scripts`、`shot.storyboard_source`、`shot.needs_update`、派發／重試的 `expected_script_*`。G3 首幀語意不變。
- 狀態：**未 push、未上線；尚未經非作者獨立 QA；真實 Postgres／HTTP e2e／前端未驗。**

## 1. `source_sha256`

`compute_script_sha256(text: str)`（`story_source_tracking.py`）：

1. 輸入必須是 `str`（否則 `INVALID_SCRIPT_TEXT`）。
2. `\r\n`、`\r` 全部換成 `\n`；**不 strip、不 trim、不折疊空白**。
3. UTF-8（無 BOM）編碼 → SHA-256 → 小寫 64 位 hex（`^[0-9a-f]{64}$`；大寫或長度不符一律無效）。
4. 文件**只存 sha，不存劇本全文**。
5. 路由收到的是 JSON 字串（必為 Unicode）；若文字無法 UTF-8 編碼，路由回 422 `INVALID_SCRIPT_ENCODING`。（注意：JSON 內孤立代理字元會在 FastAPI 預設的 422 處理器就失敗而回 500，這是全站既有行為，不是本功能新增。）
6. BOM：呼叫端若把 U+FEFF 放進文字，它就是內容的一部分（會改變 sha）。產出端須自行固定是否帶 BOM。

## 2. 資料結構（canvas `doc["production"]`；無 DB migration）

```
production.scripts[script_id] = {script_id, title, revision, source_sha256, updated_at, updated_by}
production.shots[sid].storyboard_source = {script_id, script_revision, source_sha256}   # 可選；缺＝未追蹤
production.shots[sid].needs_update = true|false                                           # 只由本功能寫入
features.story_source_tracking                                                            # 預設 true；明確 false＝關閉
```

- `script_id`、`shot_id`：`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`。`title` 1–200 字；`updated_by` 1–128 字，路由寫為 `user:<id>`。
- `revision` 從 1 起；同一 script 文字（正規化後）sha 不變 → **不遞增**（僅換行差異也不算新版本）。
- 開關位置：文件頂層 `features` 或 `production.features`，任一處明確為 `false` 即關閉。關閉時 register／apply／rebind **不寫入**，gate 放行（回 `{"source_tracked": false, "tracking_disabled": true}`）。
- 既有欄位 `shot.revision`（分鏡修訂）、`previs`、`video`、`first_frame`、`approval_status` 語意不變。

## 3. 狀態轉換（`apply_script_revision`／`rebind_shot_source`）

| 觸發 | 條件 | 動作 |
|---|---|---|
| 登錄劇本（路由 `POST …/production/scripts`） | 文字有變 | `scripts[script_id]` 寫入新 revision／sha；revision＋1 |
| 標記受影響（同一請求帶 `affected_shot_ids`） | 文字有變且清單非空 | **清單由呼叫端指定**，伺服端不自動比對劇本內容找出受影響鏡頭 |
| 受影響且未核准（`approval_status != approved`） | — | `stale=true, needs_update=true, stale_reason="script rev N affects shot"`；prompt／previs／approval_status 不動 |
| 受影響且已核准 | — | 僅 `needs_update=true, stale_reason="source rebind required"`；approval_status／previs／video／first_frame 逐欄不變 |
| 未列入清單 | — | 完全不動 |
| 人工重綁（路由 `POST …/shots/{shot_id}/rebind-source`） | expected revision／sha 等於劇本現行值 | `storyboard_source` 更新為現行版本；`needs_update=false`；若 `stale_reason` 為本功能所寫（`script rev …`／`source rebind required`）則 `stale=false`、`stale_reason=""`（上游資產造成的 stale 保留）；`reapprove=true` 才把 `approval_status` 設為 `approved` |

- 首次綁定也用 rebind（沒有獨立的「綁定」函式）。
- 任何一個 shot id 不存在 → 整批不套用（原子）。
- 已綁定另一個 `script_id` 的鏡頭被列入 → 422 `SCRIPT_MISMATCH`。
- **不會**自動改 `approval_status`、不會自動覆寫或重生成 previs／video／first_frame。

## 4. 派發／重試閘門（`resolve_storyboard_gate`，於 `dispatch_production_video`；retry 同路徑）

請求新增可選欄位 `expected_script_revision`（int ≥1）與 `expected_script_sha256`（64 字元）。**閘門位於審批閘門（403 `SHOT_NOT_APPROVED`）之前、冪等重放之前**（Chief 裁決）；全部在 enqueue 之前。

判定順序：

1. 開關關閉，或鏡頭沒有 `storyboard_source` 且 `needs_update` 不是 true → 放行（`source_tracked=false`；舊鏡頭行為完全不變，仍走既有 403／previs／首幀閘門）。
2. 有 `storyboard_source` 但 `script_id`／`script_revision` 缺或無效、script 未登錄 → 422 `INCOMPLETE_BINDING`；sha 缺 → 422 `INCOMPLETE_BINDING`，sha 非 64 小寫 hex → 422 `INVALID_SCRIPT_SHA`。
3. `needs_update` 為 true（含無 `storyboard_source` 卻被標記者）→ 409：已核准 `STALE_STORYBOARD`、未核准 `SHOT_NEEDS_UPDATE`。**不論請求帶什麼都不放行。**
4. 已追蹤但請求沒帶 `expected_script_revision` 或 `expected_script_sha256` → 422 `INCOMPLETE_BINDING`；格式錯 → 422 `INVALID_SCRIPT_SHA`。
5. 鏡頭綁定與劇本現行 revision／sha 不符（即使沒人呼叫過 apply），或請求與鏡頭綁定不符 → 409（同 3）。
6. 相符 → 放行；task payload `production.storyboard_source` 記錄綁定；`production.dispatched` 事件含 `script_revision`、`script_sha256`。

| HTTP | code | 條件 |
|---|---|---|
| 409 | `STALE_STORYBOARD` | 已核准且受影響／不符 |
| 409 | `SHOT_NEEDS_UPDATE` | 未核准且受影響／不符 |
| 422 | `INCOMPLETE_BINDING` | 已追蹤缺綁定、script 未登錄 |
| 422 | `INVALID_SCRIPT_SHA` | sha 格式錯 |
| 422 | `SCRIPT_NOT_FOUND` | 僅預留映射；目前 script 未登錄統一回 `INCOMPLETE_BINDING` |
| 409 | `CANVAS_VERSION_CONFLICT` | 新路由的 CAS／`expected_document_version` 不符 |
| 422 | `INVALID_SCRIPT_ENCODING` | 文字無法 UTF-8 編碼（路由） |

注意：REST 派發／重試與派發回應的欄位形狀**不變**（契約快照不受影響）；綁定資訊只在 task payload 與事件中。

## 5. 路由

沿用 `project_for` 專案存取檢查；以 `SELECT … FOR UPDATE` 讀取、`UPDATE … WHERE document_version = <讀到的版本>` 寫入（CAS），成功版本＋1；`expected_document_version`（可選）與目前版本不符 → 409。

- `POST /printfilm-studio/projects/{project_id}/production/scripts`
  body：`script_id`、`title`、`text`（≤2,000,000 字）、`affected_shot_ids`（≤500，預設空）、`expected_document_version`。
  回：`{script, enabled, changed, previous_revision, summary, document_version}`。`changed=false`（內容未變）或 `enabled=false` 時不寫庫、版本不變。
- `POST /printfilm-studio/projects/{project_id}/production/shots/{shot_id}/rebind-source`
  body：`script_id`、`expected_script_revision`、`expected_script_sha256`、`reapprove`（預設 false）、`expected_document_version`。
  回：`{shot_id, enabled, storyboard_source, needs_update, approval_status, document_version}`。
  `reapprove=true` 的權限層級與既有 `PATCH …/director`（可直接設 `approval_status`）相同：任何有專案存取權者。
- 兩個請求模型皆 `extra="forbid"`。

## 6. 欄位保護（`PUT /canvas` 與其他經 `canvas.service.save()` 的通用寫入）

`protect_story_source_fields`（與 `protect_first_frame_fields` 同模式，同一個 `trusted_first_frame_write=False` 旗標）：

- `production.scripts`、各鏡頭 `storyboard_source`／`needs_update`、以及 `features.story_source_tracking`（文件頂層與 `production.features`）一律以**伺服端現存值**為準：客戶端刪除、改值皆被還原；伺服端沒有而客戶端憑空新增者被移除。
- 伺服端沒有這些欄位的舊文件 → 原樣通過；其他欄位（如 prompt）仍可正常編輯。
- 只處理客戶端仍送來的 `production` 與鏡頭。**整個移除 `production` 或某鏡頭屬刪除，沿用既有行為，保護不攔**（與 first_frame 保護相同的限制）。
- 合法寫入者：上述兩個路由（直接 UPDATE，不經 `save()`）與以 `trusted_first_frame_write=True` 呼叫 `save()` 的受信任路徑。

## 7. 回滾與相容

- 新欄位皆 additive；舊讀端忽略未知欄位；舊文件視為未追蹤，派發行為不變。
- 回滾＝撤回程式 commit（純函式＋路由）。資料已寫入時：`needs_update`／`storyboard_source` 不影響舊閘門（舊程式忽略）；**不得刪除**已核准產物（previs／video／first_frame／approval_status）。
- 關閉功能：把 `features.story_source_tracking` 設為 `false`（只能經受信任寫入；`PUT /canvas` 改不動）。

## 8. 已知限制／未驗

1. 真實 Postgres、HTTP e2e、前端未驗（測試用 SQLite 與假 enqueue）。
2. 前端產線視圖（`production_view`）未曝露 `needs_update`／`source_tracked`；UI 尚未實作。
3. MCP 的 dispatch／retry／record 工具未傳 `expected_script_*`；已追蹤鏡頭經 MCP 派發會得 422 `INCOMPLETE_BINDING`（fail-closed）。MCP 也沒有登錄劇本／重綁工具。
4. 受影響鏡頭由呼叫端指定，伺服端不解析劇本內容。
5. 冪等重放在閘門之後：劇本改版後重送同一 `client_request_id` 會得 409，不回放舊任務。
6. `mark_video_pending`（pipeline 層）沒有來源比對；防線在 dispatch 的閘門（同一 `FOR UPDATE` 交易內）。
7. 整個移除 `production` 的 `PUT /canvas` 可清掉追蹤資料（見 §6）。

## 9. 與草案 v1.0 的差異（以本檔／實作為準）

- `script_id` 格式為 `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`（草案允許 `.`、`:` 與 128 字）。
- `scripts` 與 `storyboard_source` 只有 §2 列出的欄位（草案的 `note`、`source_sha256_raw`、`bound_at`、`bound_by`、`rebound_count` 未實作）。
- 沒有 `INVALID_SCRIPT_ENCODING` 以外的編碼處理（草案的「拒絕非 UTF-8 位元組」不適用：輸入已是 JSON 字串）。
- 請求需**同時**帶 `expected_script_revision` 與 `expected_script_sha256`；沒有 `expected_script_id`（script_id 取自鏡頭綁定）。
- 閘門順序：script 閘門在 403 審批之前（草案建議在其後）。
- 功能開關關閉時，登錄／標記／重綁**皆不寫入**（草案寫「script 仍可登錄」）。
- 不自動計算受影響集合；`rollback_script_binding` 純函式未實作。
- 開關不得由一般畫布覆寫修改：已由 §6 的保護落實。
