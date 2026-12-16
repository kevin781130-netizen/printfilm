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

## 2. 結論

鎖定的三視圖母版已真正進入圖片與影片的 HTTP 請求體。三個工作台都用瀏覽器操作過，假上游實際下載請求中的圖片，SHA256 與鎖定版本一致。

**尚未證明的事：** 沒有呼叫任何真實雲端 Provider，也沒有使用 GPU。「請求含有正確母版」不等於「模型採用了母版」，更不等於「角色一致」。

## 3. 真實函式呼叫鏈

```text
UI（畫布 / 影片產線 / 漫劇分集 / 短片）
 → API   tools.run_tool ｜ production video ｜ episodes.generate_episode ｜ projects.regen_image、regen_video、pipeline
 → services/tasks/service.create_task                       三個工作台共用的建單入口
     → drama/reference_resolver.attach → resolve            由綁定找到鎖定造型；核對權限、Look Revision、SHA256
     → media_models/planning.plan_items → plan_references   依實際路由判斷模型能力；不支援即拒絕建單
 → TaskRun.payload["identity_references"]                   固定清單（Manifest）
 → services/tasks/executor → identity_scope → verify        執行前再核對一次，並準備已驗證摘要的私有副本
 → ark.gen_image ｜ gen_video_i2v ｜ gen_video_seedance_body 把母版加入請求
 → tasks/upstream.observed_request → inspect_submission     送出前檢查真實 JSON；缺圖、摘要不符或放在首尾幀都不送
 → Provider HTTP
 → record_submission → TaskEvent identity.reference.*       記錄接受、拒絕或未確認
```

ComfyUI 先上傳圖片再送 Workflow，因此改為核對上傳的位元組（`note_upload` / `inspect_uploads`），缺母版就不送出 `/prompt`。

## 4. 三種工作台的綁定狀態

| 工作台 | 綁定對象 | 綁定／解除 | 生成時取用 | 瀏覽器實測 |
| --- | --- | --- | --- | --- |
| Canvas 一般節點 | `project_id + node_id` | 故事板或節點 | 本節點與直接上游節點 | 圖片 PASS；影片未在瀏覽器測 |
| Canvas 影片產線 | `asset:` / `shot:` / `video:` 節點 | 節點、產線面板 | 鏡頭節點優先，其次鏡頭使用的角色資產 | PASS |
| Drama 分集鏡頭 | `project_id + episode_id + fragment_id` | 分集頁參考區下方 | 該分鏡 | PASS |
| Short 鏡頭 | `short_project_id + shot_id` | 故事板、編輯器 | 該鏡頭，圖片與影片皆是 | PASS |

短片只能選用本人個人空間的角色；畫布與漫劇限同一專案。無權限時，建單與執行都會拒絕。

### 4.1 Canvas Revision 過期問題修復結果

| | 修復前 | 修復後 |
| --- | --- | --- |
| 過期判斷 | 比對綁定時與目前的畫布文件版本 | 比對 Look Revision 與綁定目標本身 |
| 自動儲存後 | 綁定立即標為過期 | 綁定仍有效（瀏覽器實測：文件 v2→v3，綁定時為 v1） |
| 造型鎖定 R2 後 | 標為過期 | 標為過期，並顯示「已有 R2，需更新」，生成被拒絕 |

綁定當下仍檢查文件版本以防並發，版本號留作歷史快照。

## 5. Provider 能力矩陣

「支援」只表示介面有角色參考圖欄位，且本專案已把圖放進該欄位。

| 路由 | 狀態 | 母版位置 | 證據 |
| --- | --- | --- | --- |
| Seedance 2.0 / 2.5 / fast、MiniMax-H3（多模態參考） | 支援 | `metadata.content[].image_url`，`role=reference_image` | 僅 Seedance 2.0 經假上游實測；其餘依同一 Adapter 推定 |
| Seedream、gpt-image-2（`/responses`） | 支援 | `input[0].content[].image_url` | 僅 Seedream 5.0 經假上游實測；其餘依同一 Adapter 推定 |
| 任何模型的首尾幀模式 | **不支援** | — | 拒絕建單 |
| gpt-image-2.5（`/images/generations`） | **不支援** | 網址只會出現在文字內 | 拒絕建單，瀏覽器實測 |
| sd.cpp 本地影片 | **不支援** | 只有首幀與尾幀 | 拒絕建單 |
| LocalAI 圖片、local-video | 未驗證 | `ref_images` / `reference_images`（最多 4 張） | local-video 請求體已測；未用 GPU |
| ComfyUI | 未驗證 | Workflow 宣告的參考圖槽位；槽位不足則不支援 | 只有單元測試 |

型錄 `GET /api/media-models` 的每個模型新增 `character_reference: {status, reason}`，前端據此提示，不自行猜測。

**降級：** Seedance 不能同時使用嚴格首幀與角色參考圖。加入母版後，產線預演圖與短片鏡頭圖改以參考圖送出，並用提示詞要求「從圖片 1 的構圖開始」，首幀不再保證逐像素一致。

### 5.1 不支援角色參考的影片模型：先出分鏡圖再 I2V（僅評估）

| 步驟 | 現況 |
| --- | --- |
| ① 用支援參考圖的圖片模型加母版生成分鏡圖 | 已可用 |
| ② 確認分鏡圖中的角色符合母版 | **缺少**，需要視覺 QC 或人工確認 |
| ③ 以通過的分鏡圖作首幀做 I2V | Adapter 已有首幀能力 |

技術上可行，但角色只在首幀被約束，轉身或遮擋後仍會漂移。沒有第 ② 步就自動串接，等於把未確認的臉當成母版，所以本刀不實作，不支援時直接拒絕。建議在視覺 QC 那一刀中加入，並在清單標為「間接參考」，不得標為「支援」。

## 6. 實際 Payload 證據

瀏覽器操作後，假上游收到的請求。SHA256 由假上游自行下載圖片後計算，不取自本系統的紀錄。林夏母版為 `91887a35…`，陳默母版為 `e228d561…`。

| # | 操作 | 端點 | 母版位置 | 下載結果 |
| --- | --- | --- | --- | --- |
| 1 | 漫劇第 1 鏡（林夏） | `/v1/videos` | `metadata.content[0]` | `91887a35…` |
| 2 | 漫劇第 2 鏡（陳默） | `/v1/videos` | `metadata.content[0]` | `e228d561…`，`[1]` 為上一鏡尾幀 |
| 4 | 短片第 1 鏡重繪 | `/v1/responses` | `input[0].content[1]` | `91887a35…` |
| 5 | 短片第 2 鏡重繪（未綁定） | `/v1/responses` | — | 沒有母版 |
| 6 | 短片第 1 鏡出影片 | `/v1/videos` | `metadata.content[1]` | `91887a35…`，`[0]` 為本鏡畫面 |
| 7 | 畫布影片產線 | `/v1/videos` | `metadata.content[1]` | `91887a35…`，`[0]` 為預演圖 |
| 9–10 | 解除綁定後重新生成 | `/v1/responses`、`/v1/videos` | — | 沒有母版 |
| 末 | 畫布圖片節點（陳默） | `/v1/responses` | `input[0].content[1]` | `e228d561…` |

第 1 筆請求體（簽名已遮蔽，完整保留結構）：

```json
{"model": "seedance-2.0",
 "prompt": "林夏推开旧书店的门。\n图片1是角色「林夏」的三视图设定图（正面、左侧面、右侧面），只用于保持该角色的脸、发型、体型与服装一致，不要画出三视图排版",
 "metadata": {"content": [{"type": "image_url", "image_url": {"url": "https://filmprint.test/api/ref/<signed>"}, "role": "reference_image"}],
  "duration": 5, "ratio": "9:16", "resolution": "480p", "generate_audio": true, "watermark": false, "return_last_frame": true},
 "seconds": "5"}
```

## 7. Reference Manifest

建單時寫入 `TaskRun.payload["identity_references"]`，客戶端自帶的同名欄位一律丟棄：

```json
{"schema": 1, "refs_sha256": "084af209…",
 "refs": [{"character_id": "bcbf67fb…", "character_asset_id": 13, "name": "林夏", "look_id": "d6868ab2…", "look_revision": 1,
   "sheet_asset_id": 15, "sha256": "91887a35…", "layout": "front_left_right", "role": "reference_image",
   "target": {"kind": "drama", "project_id": 4, "episode_id": 4, "fragment_id": 7}}],
 "support": {"video:7": {"channel_id": "…", "protocol": "openai", "upstream_model": "seedance-2.0", "status": "supported", "reason": "…"}}}
```

簽名網址不落庫，只存 `identity-sheet:{sheet_asset_id}:{sha256}`。實際結果寫入 `TaskEvent`：

| 事件 | 意義 |
| --- | --- |
| `identity.reference.accepted` | Provider 以 2xx 收下含母版的請求；**不代表模型採用** |
| `identity.reference.rejected` | Provider 明確拒絕，附狀態碼與原因 |
| `identity.reference.unconfirmed` | 逾時或斷線，無法確認 |
| `identity.reference.not_sent` | 任務完成但沒有送出母版（模擬模式或沿用舊素材） |
| `identity.reference.refused` | 建單前就拒絕，另存一筆失敗 TaskRun |

主要拒絕代碼：`IDENTITY_REFERENCE_UNSUPPORTED`（422）、`IDENTITY_FORBIDDEN`（403）、`IDENTITY_LOOK_REVISED`、`IDENTITY_SHEET_MISMATCH`、`IDENTITY_UNBOUND`、`IDENTITY_CHANGED`（409）。`IDENTITY_REFERENCE_NOT_SENT` 發生在執行階段，任務標為失敗。

## 8. 測試結果

| 指定測試 | 結果 | 方式 |
| --- | --- | --- |
| 自動儲存不使綁定過期 | PASS | 瀏覽器（文件 v2→v3，綁定仍有效）、自動測試 |
| Look Revision 改變後標記舊引用 | PASS | 瀏覽器、自動測試 |
| 漫劇鏡頭可綁定 | PASS | 瀏覽器、自動測試 |
| 短片鏡頭可綁定 | PASS | 瀏覽器、自動測試 |
| 解除後不殘留 | PASS | 瀏覽器（重新整理、重新生成）、自動測試 |
| 不同角色不互相污染 | PASS，有限制 | 母版不混用；連戲用的上一鏡畫面見第 9 節第 2 點 |
| 權限不足拒絕派發 | PASS | 自動測試（建單與執行）；瀏覽器環境只測他人 API 讀取與綁定 |
| SHA256 不符阻止生成 | PASS | 自動測試 |
| Payload 含正確參考圖 | PASS（假上游） | 瀏覽器、自動測試 |
| 不支援模型不虛報 | PASS | 瀏覽器、自動測試 |
| 取消、重試、逾時、版本衝突 | PASS | 自動測試 |

| 套件 | PASS | FAIL | SKIP |
| --- | --- | --- | --- |
| 後端全量（暫存 PostgreSQL 16） | 3825 | 0 | 15 |
| 前端 `npm test` | 435 | 0 | 0 |
| 前端 `npm run build` | 成功 | — | — |
| 瀏覽器檢查（Chromium，真後端＋假上游） | 24 | 0 | 0 |
| 真實 Provider、GPU | — | — | 未執行 |

瀏覽器檢查中，換模型、提出並鎖定 R2、他人帳號存取這三件事由測試腳本直接改資料或呼叫 API，其餘為畫面操作。

上表後端為第三輪全量（最終程式碼），pytest Exit Code 0，耗時 12 分 17 秒。三輪結果：

| 輪次 | PASS | FAIL | SKIP | 耗時 | 失敗原因與處理 |
| --- | --- | --- | --- | --- | --- |
| 1 | 3821 | 1 | 15 | 865.82 秒 | `test_kepu_video_workflow` 的假資料庫物件沒有 `flush`。短片重繪改為與建單同一交易，被拒絕時鏡頭狀態才會還原；已補齊測試物件 |
| 2 | 3824 | 1 | 15 | 800.35 秒 | `test_reference_media_security::test_local_resolvers_read_signed_and_internal_urls_without_http`，見下 |
| 3 | 3825 | 0 | 15 | 737.95 秒 | — |

第二輪的失敗來自本刀之前就有的測試寫法：它把簽名末位固定換成 `0` 當作竄改，簽名本來就以 `0` 結尾時（約 1/16）等於沒改，網址自然仍有效。以 1600 個網址重現：117 個以 `0` 結尾、內容未變而被接受，其餘 1483 個真正被竄改的全部被拒絕，簽名驗證本身沒有問題。失敗當次的網址沒有留在日誌中，所以這是依機制與重現結果的判斷。經核准後改為末位必定改變，單項連跑 40 次通過，再重跑全量。

15 項略過：12 項是已停用的團隊協作功能，2 項缺少 FIX 03 真實引擎產物，1 項需要啟動中的 LM Studio。

oxlint 有 2 個警告，沒有錯誤：`IdentityScope` 的 react-refresh，以及 `EpisodeEditPage` 的 `reload` 依賴。

瀏覽器測試環境在驗收後已關閉，最終階段**沒有**重跑瀏覽器測試。上述結果來自同一份程式碼稍早的實測（之後只改過測試與文件），證據為第 6 節的請求紀錄與第 10 節的截圖。

### 8.1 NOT RUN

| 項目 | 原因 |
| --- | --- |
| 真實雲端 Provider 生成 | 沒有使用任何真實憑證 |
| LocalAI、local-video、sd.cpp、ComfyUI 真實 GPU 生成 | 本刀未啟動 GPU 引擎 |
| 角色一致性的視覺評估 | 屬視覺 QC，不在本刀範圍 |
| 畫布一般節點生成**影片**的瀏覽器操作 | 只在瀏覽器測了圖片與影片產線 |
| 取消、重試、逾時、SHA256 不符的瀏覽器操作 | 只有自動測試 |
| 團隊專案的瀏覽器操作 | 只有自動測試 |

### 8.2 安全檢查

| 檢查 | 結果 |
| --- | --- |
| 待推送的全部差異（`6670c11..HEAD`）掃描 API Key、Token、密碼、私鑰、含帳密網址 | 命中 1 筆，為測試假字串 `loopback-dummy`，非憑證 |
| 簽名參考圖網址 | 不寫入資料庫，報告內已遮蔽 |
| 暫存資料庫、測試腳本、生成媒體 | 未納入版本控制 |
| 截圖 | 只有合成圖形與測試專案，沒有真實人物或帳號 |
| `git diff --check` | 通過 |

這是樣式比對加人工檢視，不是完整的安全稽核或滲透測試。

## 9. 未完成與限制

1. **未做真實 Provider 與 GPU 驗收。** 角色是否真的一致仍未知。
2. **短片連戲圖可能帶入其他角色。** 未綁定或綁定他人的鏡頭，仍會參考上一鏡畫面（原有功能），母版本身不會混用。
3. **未涵蓋的入口：** Agent 的角色解析與漫劇舊畫布的資產影片（`asset_video`）不會自動帶入母版。
4. `PUBLIC_BASE_URL` 必須是雲端可存取的公網位址，否則送出前就停止並說明原因。簽名網址有效 15 分鐘、可讀 5 次，Provider 排隊過久才抓圖可能失敗。
5. SQLite 只有單一寫入者，拒絕紀錄可能寫不進去；拒絕本身仍有效。PostgreSQL 正常。
6. 舊綁定不會自動升級到新 Look Revision，須由使用者逐處確認。
7. 批次查詢未新增（見 1.3）。視覺 QC、自動重拍、Autopilot、LoRA 訓練依限制未做。
8. 沒有新增資料表，GPU Lease 與 Model Router 未改；未動 MAIN、未部署；只推送到功能分支。

### 9.1 建議的 KNIFE 05 工作（未開始，等待核准）

1. 用真實 Provider 與本機 GPU 各做一次小規模驗收，確認模型確實採用母版。
2. 視覺 QC：比對成品與母版，並提供人工確認。
3. 有 QC 之後，再做 5.1 的「分鏡圖 → I2V」流程。
4. 短片連戲圖依角色綁定決定是否帶入上一鏡。
5. 補上 Agent 與 `asset_video` 入口。

## 10. 截圖

![漫劇鏡頭綁定](images/knife04/01-drama-bound.png)
![短片鏡頭綁定](images/knife04/03-short-bound.png)
![畫布自動儲存後仍有效](images/knife04/04-canvas-autosaved.png)
![影片產線派發](images/knife04/06-production-sent.png)
![解除綁定](images/knife04/07-drama-unbind.png)
![模型不支援提示](images/knife04/08-unsupported-notice.png)
![不支援時拒絕生成](images/knife04/09-unsupported-refused.png)
![造型改版後標記過期](images/knife04/10-look-revised.png)
![畫布圖片節點](images/knife04/12-canvas-image.png)

## 11. Commit

| SHA | 內容 |
| --- | --- |
| `6af6cc6` | 起點（KNIFE 03） |
| `0412941` | 設計與契約測試（實作前） |
| `a8208c9` | Canvas 版本語義、漫劇綁定、解除綁定 |
| `326e2b2` | Reference Resolver、派發、送出前核對與紀錄 |
| `b8bd57f` | 前端 |
| 本文件所在提交之前一筆 | 修正隨機失敗的簽名竄改測試 |
| 本文件所在提交 | 交付報告與截圖 |
