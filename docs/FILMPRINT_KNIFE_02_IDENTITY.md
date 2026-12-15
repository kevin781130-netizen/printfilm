# KNIFE 02｜角色身份資料契約與驗收

日期 2026-12-15。分支 feat/filmprint-character-identity-20261214，起點 5813828868023fc41922f61da1f2a17d038560f6。此報告與實作同一提交，可用 git log -1 -- docs/FILMPRINT_KNIFE_02_IDENTITY.md 取回 SHA。

## 寫入與讀取

- GET /api/drama/assets/{asset_id}/identity 讀角色。舊案回 NOT_CONFIGURED、revision 0，不自動映射、不遷移九槽位。角色資料唯一來源為 DramaAsset.params._filmprint_identity_v1。每張母圖素材的 _filmprint_sheet_v1 只保存所屬角色資產鍵與內容摘要，防止他角誤用。兩次寫入同一交易。
- POST 同路徑，所有命令必填 request_id、expected_revision。相同命令重放返回原 receipt 與最新視圖，重用編號改內容或版本衝突回 409。角色 revision 每次成功異動加一，Look revision 僅在新增該 Look 的版本時遞增。保留歷史鎖定證據，以 locked_revisions 判斷各造型目前鎖定版。
- propose 提供單一 sheet_asset_id、layout（front_left_right 或 front_side_back）與可選 style、appearance、costume。首次由伺服器建立 character_id。省略 look_id 建新造型，指定已有 look_id 追加待審版本。只接受本專案私有、可完整解碼的橫向 PNG/JPEG/WebP 靜圖，最多 20 MiB、4000 萬像素。media_version 使用內容 SHA256，不接受任意檔案路徑或外部 URL。整圖保留，不裁切。
- lock、bind_canvas、bind_short 都要提交 character_id、look_id、look_revision。lock 另需 confirmed=true 與預覽 sha256，重新讀檔驗證後記錄操作者及時間。鎖定新版時將舊綁定標記 stale。鎖定是人工決策，未做人物辨識。
- bind_canvas 必填 node_id、document_version，核對專案、節點與既有角色鍵，製片節點另核 productionAssetId 與 assetRevision。bind_short 必填 short_project_id、shot_id、shot_version，核對同一擁有者。無團隊到個人短片的授權橋接，拒絕此種跨範圍綁定。兩種目標的快照集中存於來源角色 bindings，無第二份可編輯角色資料。讀取時比對畫布文件版或短片鏡頭版，失效則標示 stale。畫布任何改版都採保守過期策略。
- 沿用漫劇擁有者授權。團隊另查有效成員與 X-Edit-Session、X-Edit-Token、X-Edit-Version 租約。畫布分享資格本身不授予定型管理權。跨專案匯入保留可攜欄位，移除兩個保護區。通用 ORM 更新與刪除不得破壞受保護資料。新版本須走服務。沒有新增資料表或正式資料回填。

## 檔案

|路徑（相對 backend）|變更|
|---|---|
|app/api/drama/assets.py|沿用漫劇認證與路由處理查寫及提交|
|app/services/drama/character_identity.py|命令契約、母圖驗證、鎖定、寫入衝突、快照|
|app/models_drama.py|保護欄位與 ORM 寫入防護|
|app/printfilm_studio/integration/assets.py|畫布匯入與一般素材輸出過濾|
|app/services/teams/content.py|獨立複製資產時過濾|
|app/services/drama/asset_reference_views.py、app/services/drama/media_library.py|一般引用與素材庫輸出移除保護欄位|
|app/services/teams/edit_locks.py|SQLite 租約讀取補回 UTC|
|tests/test_character_identity.py|兩種資料庫的 API、資料完整性與權限測試|

## 獨立審查與剩餘限制

本機 Qwen3VL-4B-Instruct Q4_K_M 在獨立 CPU 程序唯讀審查中間版本差異，未提供工具權限，未送雲端。最初本機連線中斷，另一個權重與執行器不相容，改用既有相容權重完成。獨立模型回覆末段因輸出上限截斷，另以程式碼複核與測試驗證發現。

- 採納 JSON 格式差異與綁定過期風險。使用資料庫原始表示進行條件更新，避免重新序列化造成誤判。重查目標版本，保留歷史快照。
- 逐項核實列鎖、params 歷史檢查、複製過濾與租約順序。寫入前已鎖行、核對租約，未採用把授權放到取得資源範圍之前的建議。驗證撤銷成員、錯代次、過期 ORM 工作階段、跨專案與錯角色。
- 防線位於應用服務與 ORM。直接操作資料庫或未來新增的批次 SQL 不受 ORM 事件約束。未做資料庫觸發器。未導入雲端母圖、UI、生成 payload、視覺 QC 或自動生成。後續派發仍須重驗授權、原檔摘要和目標版本。
- 回滾應保留 JSON 及私有原檔，停用身份寫入後先做備份，舊版不具保護欄位的寫入防護。已測交易回滾，未演練正式環境降版。

## 驗收紀錄

Windows PowerShell 5.1、Python 3.12.12、SQLite、PostgreSQL 16、Node 24.20.0。測試使用隔離臨時叢集與本機回環，REQUIRE_E2E_INFRA=1。未存取既有 PostgreSQL 資料。前端用 KNIFE 01 原五個檔案及 node --experimental-strip-types --test，後端用 python -m pytest -p no:cacheprovider -q -rs --tb=short 和 KNIFE 01 原十一個檔案加下列六個檔案。

|範圍|PASS|FAIL|SKIP|
|---|---:|---:|---:|
|KNIFE 01 後端|161|0|0|
|KNIFE 01 前端|41|0|0|
|相鄰回歸 test_media_library.py、test_printfilm_studio_assets.py、test_team_content.py、test_team_edit_locks.py、test_team_lock_fencing.py|31|0|0|
|test_character_identity.py，9 個情境 × 2 種資料庫|18|0|0|
|合計|251|0|0|

首次加入舊 JSON 測試的執行結果為後端 208 PASS、2 FAIL。兩次失敗均在 fixture SQL 將 JSON 的 :1 誤解為參數。調整為綁定原始字串後重跑全組，所有原斷言保留。後端最終 210 PASS，exit 0，既有 FastAPI on_event 棄用警告 4 項。前端 41 PASS，exit 0。

- 後端日誌 %TEMP%/filmprint-k01-pg-_k7cqm6w/backend.log，SHA256 34b95f60d126dc60e199b86cd33cdd1ad9b4f3ba39522f5f5795bf237c963572
- 前端日誌 %TEMP%/knife02-86280c39-7cba-4083-b5b8-41b2e63ca944.log，SHA256 c511a6d0b5ffa440000cb2c1e3de8c0789dfe576e253f09f46082e8a2bf1b46e

僅為後端契約與定向回歸。測試圖片是隔離測試素材，無真實生成或視覺品質結論。未執行前端 UI、Production Build、GPU 或 P0 封版驗收。
