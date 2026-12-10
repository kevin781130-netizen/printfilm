# PRINTFILM 最終非生成驗收

日期：2026-12-11（Asia/Taipei）。狀態：**NON_GENERATION_RELEASE_READY**。
此狀態只涵蓋非生成產品 Gate，不代表 AI 模型、付費 Provider 或 GPU 生成已驗收。

## 基準與缺陷結論

工作分支：`feat/model-library-bootstrap-20261207`。
本輪開始 Local／Remote HEAD 均為 `d4a957fa4b7ac8c3f3528706b631deb6278bb889`。

| 修復 | 結果 | 最終證據 |
|---|---|---|
| FIX-006 私有媒體 Proxy | PASS | 原 +8 行原樣保留；真實 5173 PNG、MP4、MP3 HTTP 200 且 MIME 正確；Range 206／Content-Range、Anonymous 401 |
| FIX-001 設定與生成解耦 | PASS | 原 Service／OutlineStep／測試及報告雜湊不變；#594 已存設定與刷新實機 PASS；無隱含生成 |
| FIX-002 來源與模型路由 | PASS（非生成） | 同一後端政策過濾目錄與派發；有效來源／Provider 標籤一致；LM Studio 僅 GET /v1/models；無雲端 fallback |
| FIX-003 Presence／UI | PASS | 實機零 Presence socket、無重連狀態；合法分享保留；#595 自動保存與重載 PASS |

FIX-006 的 Owner／Anonymous／未授權身分完整 Gate 與 If-Range、素材 SHA 詳見原報告；
本輪未修改媒體授權層。FIX-001 的原 #377 owner UI 仍缺合法登入來源，沒有假稱已復驗該擁有者專案。

## 統一回歸

| 範圍 | 結果 |
|---|---|
| Backend 目標／Provider／Model Routing／既有 FIX-001 | PASS |
| MCP 非生成合約、scope、唯讀限制 | PASS |
| Engine Registry／Controller 契約、埠安全檢查 | PASS；實際 9100 health 200、ok=true |
| 私有媒體繞過／參考素材安全、簽章安全 | PASS |
| Backend 合計 | **99 passed，0 failed**，10 個既有 deprecation／OpenAPI 警告 |
| Backend compileall | PASS，exit 0 |
| Frontend 目標合約／畫布編碼／節點／渲染／分享分類 | **33 passed，0 failed**，單工執行 |
| Frontend TypeScript／Build | PASS，exit 0 |
| Admin TypeScript／Build | PASS，exit 0 |
| git diff --check | 產品及本輪差異 PASS；原 FIX-006 報告的 Markdown 換行例外見下文 |

Build 的既有大型 chunk、drama.ts 靜態／動態匯入警告未擴大處理。測試未啟動實際 Provider／GPU。
首次 staged 全量 whitespace 檢查指出 FIX-006 報告第 3 行的既有 Markdown 雙空格硬換行。
依使用者要求保留該報告原始位元組，不修改已驗收成果；最終 staged 檢查只排除這一份
已核對原始 SHA 的文件，其餘所有差異通過。沒有改動全域 Git whitespace 設定。
Frontend 初次擴充測試因 Vite 共用快取 EPERM 與舊團隊文案斷言失敗，改單工與新分享契約後全數通過。

精確命令與輸出保存在 `.work/real-machine/final-two-knives/`：
backend-final.log、frontend-final.log、frontend-typescript.log、admin-typescript.log、
frontend-build.log、admin-build.log、compileall.log。這些本機日誌不推送。

## 真實服務資料流驗收

使用原 5173／5174、一個 Headless Chrome 工作階段、停用 GPU 加速，正常表單登入。
沒有 Token 注入、認證繞過或替代 Proxy。16 個瀏覽器 Gate 全通過。

- #594：打開全域設定、讀取已存 Summary、刷新再讀；沒有 LLM 或派發請求。
- #593：三種私有媒體在 5173 正確解碼／metadata；Range 206、匿名 401；分享 GET 200。
- 模型預設面板可刷新清單；實際圖片來源 cloud、影片 local、文字 local，列出 Provider 與真正上游文字 ID。
- 雲端圖片沒有有效路由時正確列空並提示不可用；不以 dummy 憑證冒充成功。
- LM Studio 回報七個非 embedding 模型；既有 qwen9b 邏輯別名仍相容，但畫面顯示真正 upstream ID。
- Studio 刷新、離開、重開都沒有 `/presence` socket；保留有效專案分享與擁有者控制。
- 唯一新增資料：UAT 畫布 **#595**，名稱以 `UAT-FINAL-NON-GEN-` 開頭。透過 UI 加入文本節點，
  自動 PUT 保存後刷新讀回，資料留供使用者檢查；沒有生成、上傳新媒體或建立邀請。
- Admin `/engines` 與 `/workflows` 控制及正式 GET API 均正常（200）；未套用 Profile、切換來源或修改 Workflow。
- MCP 真實 `/api/admin/mcp?project_id=593`：initialize、ping、tools/list、discover_models、
  get_production_status 均成功；超出 593 的 scope 查詢 377 得到 **403 MCP_PROJECT_FORBIDDEN**，為正確安全拒絕。

#593 的圖片自然尺寸／版面自動保存嘗試被護欄全部攔截，沒有把回絕寫成保存成功；
多次 GET 的原畫布 SHA 一致。實際可寫 Gate 使用獨立 #595。細節與保護的欄位在 FIX-003 報告。
browser-results.json、model-defaults.png、controller-health.json 留在本機證據目錄。

## 運行保護與明確限制

Backend 本輪僅重載 8000，沿用既有環境／憑證與 app.main API。
因原 startup 會恢復舊 GPU 租約甚至送取消，使用 `.work/real-machine/final-two-knives/startup-guard/`
本機啟動護欄略過該步，並停用 DB bootstrap、Scheduler／Poller。護欄不納入產品提交。
Controller／Frontend／Admin 與使用者其他應用沒有被停止；未更動使用者 PowerShell 工作階段。

驗收前後 Scheduler／Poller／Watchdog 皆 disabled；未重派或重試六筆舊任務。
未執行模型載入／卸載、chat/completions、H3、ComfyUI 推論、GPU 壓力測試或真實生成。
Backend 目前仍在非生成護欄模式，原 GPU 啟動恢復與真實生成就緒度未測，不能視為 GPU Release Ready。

此護欄只限制啟動副作用，不取代 API 或授權；新增「未設定文字來源」防禦邊界以隔離測試驗證，
實機維持原本已設定文字 Provider，未為測試改動正式來源／憑證。

## 本地客製化與上游相容

既有 `LOCAL_UPSTREAM_INTEGRATION_POLICY.md` 原樣保留；真正上游 URL 與共同基準仍待確認。
未新增 Remote、分支、Model／Provider／Engine Registry、TaskRun 或資料庫。

新客製政策集中在 effective_compute.py 與 collaborationPolicy.ts；共用核心只接入讀取、候選路由、
固定路由與目錄邊界，避免只在 UI 隱藏後仍被直接 API 繞過。原邏輯 ID／API 路徑與輸入 body 保留。
高衝突面仍是 model_settings、logical_model_router、media runtime、Studio UI 整合點；
上游同步必須經 Adapter／安全／持久化合約測試，不能直接目錄覆蓋。

## 未完成與延後

- 真實 AI 文字、圖片、影片、音訊生成、Provider 費用與品質：**DEFERRED_GENERATION**。
- 實機切換本機／雲端正式設定：未執行；切換組合由隔離測試覆蓋，保留使用者目前設定。
- 真實雲端 API 憑證驗證、權重載入、LM Studio JIT、GPU Lease 舊任務恢復：未執行。
- 原 #377／#592 owner UI 缺合法憑證；Member 媒體 Gate 缺既有合法成員條件，沿用原報告限制。
- 本輪沒有回訪全部歷史入口，也未宣稱其他未列缺陷或生成驗收已通過。

## Git 交付收據

- 統一修復 Commit SHA：`2baf2a13657689a794af36990e59cf29bd2c148d`（四刀、測試與報告共 43 檔）。
- Push SHA／Local HEAD／Remote HEAD：本報告 Git 收據提交所指的最終分支 HEAD；
  使用 `git log -1 --format=%H -- docs/FILMPRINT_FINAL_NON_GENERATION_ACCEPTANCE.md` 可解析其數值。
  收尾必須正常 Push 並以 `git ls-remote` 核對三者相同，結果寫入下列數值收據與交付訊息。
- 最終數值收據：`.work/real-machine/final-two-knives/git-receipt.json` 及交付訊息。
- 本文件無法內嵌「包含自身文字的提交」之 SHA；以修復提交數值、最終分支引用與外部驗證收據避免循環。
- 僅提交批准的產品程式、測試、四份 Knife 報告、整合政策及本報告；排除 .work、憑證、資料庫備份、日誌、素材。
- 原有四個其他未追蹤檔保留，不納入本次提交；13 個原有修改／檔案在提交前逐檔雜湊相同。
- 不使用 force、reset、clean、stash、rebase 或 merge；若 Remote 分歧即停止，不覆蓋。
