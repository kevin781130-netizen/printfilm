# FILMPRINT 正式交付報告

**RELEASE_READY 僅適用於本機手動選模交付範圍，並以 GitHub 回讀同一提交為生效條件。** 本報告取代 KNIFE15 的交付範圍判斷，保留原驗收紀錄及未通過項目。

## 版本與同步

- Repository 為 [kevin781130-netizen/printfilm](https://github.com/kevin781130-netizen/printfilm)，指定分支為 `fix/knife02-model-evidence-20261212`。
- 封版前 Local 和 GitHub HEAD 均為 `e92d7fcd2b124676670968b040bd4b42bf41c05c`。封版版本包含該基準與經逐檔審查的 KNIFE15 修復及測試。原開發工作區不在交付差異中。
- 最終 Git HEAD 為新增本報告的 Release Commit。可在該分支執行 `git log -1 --diff-filter=A --format=%H -- docs/FILMPRINT_FINAL_RELEASE_REPORT.md` 取得固定 SHA。提交本身無法嵌入自己的完整 SHA。推送後的本機交付副本記錄精確 SHA 和遠端回讀結果。
- 發布條件為正常 push 後 `git rev-parse HEAD` 等於 `git ls-remote origin refs/heads/fix/knife02-model-evidence-20261212` 回傳的 SHA。未合併 MAIN，未建立公開 Release。

## 驗收依據

本輪沿用本機 `.work/release-certification/KNIFE15-20261213-062114/` 的證據。以下相對路徑以該目錄為準。原始媒體、帳密、資料庫、私有設定及大型日誌不隨 Git 交付。

`00_git/sync.json`、`02_services/preflight2.json` 均指向上述基準。KNIFE15 以有未提交修復的工作樹分階段測試。當時的 `00_git/changes.patch` 實際只保留 10 檔差異統計，與本次 81 行新增、10 行刪除相符。已另核對修改內容、測試檔、日誌時序和媒體 SHA-256。缺少當時完整程式樹雜湊，不能宣稱最終提交曾逐位元重測。

| Gate | 結果 | 證據及適用邊界 |
|---|---|---|
| A Git | 推送後核對 | 兩個 worktree 已分開審查。只提交 KNIFE15 修復、必要測試、私有結果忽略規則及本報告。同步以遠端回讀為準。 |
| B Backend / Frontend / Admin | PASS | 後端 3,761、前端 422、管理端 80、Windows runner 15 項通過，兩套 production build 成功。見 11_regression/ 下的 backend.log、retest.log、admin-test.log、runner15.txt、status.txt。 |
| C 資料庫與持久化 | PASS | PostgreSQL 隔離資料庫。專案 1 上傳成功，畫布三次 PUT 200，重新載入 GET 200。服務重啟後模型路由與歷史生成結果可讀。見 browser_e2e.json、04_model_discovery/current.json。 |
| D 本機 LLM | PASS | LM Studio 動態列出模型，qwen4-35b-a3b-abliterated-ud 回覆 OK，HTTP 200，27.884 秒。真實 Agent 另測通過。見 04_model_discovery/inference.json、11_regression/live.log。模型 ID 僅為歷史紀錄。 |
| E 圖片 | PASS | 手動選擇 local-comfyui-image:minimax-h3-image，兩張 2048×2048 PNG。兩次均觀察到三個權重開檔或映射。見 06_image_generation/manual2.json 與 handoff.json。 |
| F 影片 | PASS | local-video:sd-cpp-local 的四項程序權重參數相符。首輪多出音軌，修復後任務 4 交付無聲 WebM，832×480、56 幀、2.339 秒。見 07_video_generation/video2.json、probe.json。MP4 為另行轉製。 |
| G GPU | PASS | RTX 5090 依序完成圖片、影片、圖片及修復後影片。管理 API 控制卸載，四輪租約成功，結束時 active 為 0，均於 30 秒內回到基線加 512 MiB 以內。見 gpu_lifecycle.json。 |
| H Studio 瀏覽器 | PASS | Chrome 登入、Studio 專案重開、上傳和畫布保存，以及生成頁圖片預覽、影片播放和下載。最終下載雜湊與本地成果一致。未驗證從畫布按鈕完成全部生成和匯出。見 browser_e2e.json、09_browser_e2e/。 |
| I MCP | PASS（既有唯讀功能） | 既有 18 個工具、初始化、ping、狀態及專案範圍查詢。原驗收基準 fe99d119935d8b9495a7fd9410459b023be908e8 是本版祖先，MCP API、server 與測試檔沒有變更。見 docs/FILMPRINT_FINAL_NON_GENERATION_UAT_CLOSEOUT.md 第 3 節。未擴大至寫入工具實測。 |
| J 安全及權限 | PASS（已驗項目） | 管理端未授權查詢 401，MCP 普通用戶及跨專案查詢 403。保留下載憑證策略與既有模型信任檢查，排除私有影片結果。見 10_failure_recovery/check.json 及既有 MCP 報告。 |
| K 交付範圍 | PASS | 固定交付本機手動模型工作流，未加入 Scanner、Adapter、Bridge 或新資料庫、API、前端功能。 |

## 已交付修復與限制

- Windows runner 測試直接啟動持有檔案的 Python 程序，仍核對三個權重。通用本機啟動器預設等待 300 秒，保留自訂值及暫停舊佇列的設定。
- 下載避開缺少 CORS 標頭的預覽快取。影片播放出現部分中止請求，但實際播放時間前進且下載內容一致。
- 本機明確要求無聲影片時，在交付前移除音軌。驗收工具支援 WebM 與容器時長。請求 2 秒、16:9，實際 2.339 秒、832×480，未保證逐幀精準時長及比例。
- 首個 LLM 候選載入失敗，換用另一個本機候選成功。沒有將特定模型寫死為交付預設。既有本機模型、相容工作流、授權及可用硬體仍為部署前提。
- 全量結果合計 4,278 通過、13 跳過、0 失敗、0 錯誤。12 項已停用團隊功能和 1 項需明確啟用的 LM Studio 測試跳過，後者另測通過，未重複計數。後端有 14 項警告，另有 runner 設定及建置分塊警告。前端曾因 5173 埠占用失敗，釋放後全量通過。

## 延後與未驗證項目

| 原 Gate | 狀態 | 原因 |
|---|---|---|
| G09 | 延後，未通過 | 模型包同步回傳 DISABLED。 |
| G10 | 延後，未驗證 | 正式來源冷下載及快取重用未完成。 |
| G11 | 延後，未完成 | 七個本機檔案有 SHA-256，尚未對照核准來源。 |
| G12 | 延後，未通過 | 缺少已驗收的自動選模綁定，API 回傳 422。 |

原雙模型 runner 仍為 BLOCKED / sync_incomplete，未取得 MEDIA_SMOKE_PASS。無人介入的自動交接、所有動態 API、全套故障注入、完整瀏覽器生成至專案匯出以及 MCP 寫入工具均未完成全流程驗證。

本輪只做封版查核。沒有執行推論、下載或載入／卸載模型、啟動 Scheduler 或 Poller、重跑回歸、建置或瀏覽器測試。若遠端核對失敗，交付狀態為 PUSH_BLOCKED，以上判定不生效。
