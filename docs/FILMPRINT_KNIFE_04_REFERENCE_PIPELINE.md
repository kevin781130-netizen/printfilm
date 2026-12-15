# KNIFE 04｜角色母版進入生成流程

## 1. 設計（實作前提交）

**不新增資料表、不新增路由。** 身份真相仍只有 `DramaAsset.params._filmprint_identity_v1`。

### 1.1 三種版本分開

| 版本 | 來源 | 改變時 |
| --- | --- | --- |
| Canvas Document Revision | `canvas_documents.document_version` | 只在綁定當下做並發檢查，之後留作歷史快照；**不再使綁定過期** |
| Character Identity Revision | 身份 JSON 的 `revision` | 每次寫入的 CAS（`expected_revision`） |
| Look Revision | `looks[look_id][].look_revision` | 同造型鎖定新版時，舊綁定標記過期 |

綁定只在以下情況過期：造型有新鎖定版、綁定被取代、解除、目標已刪除、畫布節點改指其他角色資產或製片資產換版。短片 `shot.version` 會被生成本身遞增，因此也只作綁定當下的並發檢查。

### 1.2 `POST /api/drama/assets/{asset_id}/identity` 增量動作

既有 `propose / lock / bind_canvas / bind_short` 的欄位與回應不變。

```json
{"action":"bind_drama","request_id":"…","expected_revision":2,
 "character_id":"…","look_id":"…","look_revision":1,"episode_id":10,"fragment_id":20}

{"action":"unbind","request_id":"…","expected_revision":3,"character_id":"…",
 "kind":"drama","fragment_id":20}
```

`unbind` 依 `kind` 帶 `node_id`（canvas）、`short_project_id + shot_id`（short）或 `fragment_id`（drama）。
解除不刪紀錄：該筆標記 `stale=true` 並加上 `unbound_at / unbound_by`。讀取時過期綁定附 `stale_reason`。

### 1.3 批次查詢

不新增。前端已有限流、去重的逐角色讀取（KNIFE 03），後端派發在同一次資料庫查詢內解析整個專案的綁定，目前沒有需要批次 API 的場景。
