# KNIFE FIX-001 — 漫劇設定與 LLM 生成解耦

日期：2026-12-11（Asia/Taipei）。最終狀態：**FIX001_PASS**。

## 結果與範圍

頁面掛載／刷新僅讀取既有資料或觀察已在執行的任務，不再補派摘要、資產抽取及分集生成。
已存 Summary 即使 summary_status=pending／failed 也能顯示、編輯與保存；沒有 Summary 時可手動編寫。
只有明確按下「生成摘要／重新生成」才會送既有摘要命令。Provider 失敗不會阻擋設定載入，
也不會在本地隔離層重試或切換雲端。

## 基準與工作目錄保護

- Branch：`feat/model-library-bootstrap-20261207`。
- 開始／結束 HEAD：`d4a957fa4b7ac8c3f3528706b631deb6278bb889`。
- 只修改一個既有產品檔案 OutlineStep，新增一個本地 Service。Backend 產品程式、API、授權與資料模型未修改。
- 已驗收 FIX-006 的 `frontend/vite.config.ts` 完全保留：SHA256
  `8f2e95b6552bc22f3d4df3e4f58b1728ca7aea484404ad4520159078bfba257f`。
- 五個原有未追蹤檔（mock audio、完整審計、FIX006、ROUND03 驗收與 freeze 報告）均逐檔雜湊核對，不曾覆寫。
- 沒有 staged 變更、Commit、Push、remote／分支調整、MAIN 操作、Reset、Clean、Stash、Merge 或 Rebase。

## 根因及最小修復

原 OutlineStep 的掛載 useEffect 包含 runSummary、ensureAssetsSeeded、runEpisodeScripts：
缺少完成狀態時，讀頁就可能透過 POST 建立文字任務。另以 `summary_status === completed`
作為顯示／編輯已存 Summary 的前提，讓歷史 Provider 401 與設定讀取綁在一起。

Backend `app/api/drama/scripts.py` 的 GET／PATCH 原本就是純資料操作；摘要生成另外經
`app/api/drama/agents.py` POST → `services/drama/jobs.py` → 既有 TaskRun／llm_client／Provider Adapter。
因此不需要修改 Backend，也不新增設定 API、模型路由或另一套任務系統。

新的 `features/drama-settings/service.ts` 以 `Pick<typeof dramaApi, ...>` 約束可用介面：
read 僅 GET script/project，save 僅 PATCH script，generateSummary 才 POST 原本 script_summary。
不複製 API payload／response 型別，不內建 Provider 或 fallback。

必須修改共用頁面的理由：原副作用由 React useEffect 擁有，單新增 Adapter 無法阻止舊流程執行。
本輪移除掛載補派與無人呼叫的資產補派函式；保留顯式分集操作及既有任務的唯讀進度觀察。
顯式摘要成功後也只刷新／觀察，不另補派任務。原 Backend 顯式摘要命令後續編排保持原樣。

摘要錯誤顯示改用固定安全訊息，不將 Provider 的原始錯誤文字／可能的憑證內容放入這個設定畫面。
這不代表整個產品的所有錯誤出口已完成脫敏；Backend 原錯誤欄位合約未變。

## 修改與新增檔案

| 檔案 | 修改 |
|---|---|
| frontend/src/pages/drama/OutlineStep.tsx:24 | 連接本地 Service；僅明確按鈕呼叫生成 |
| frontend/src/pages/drama/OutlineStep.tsx:227 | 掛載改 GET／唯讀輪詢，清除 timer，舊路由回應不更新已離開頁面 |
| frontend/src/pages/drama/OutlineStep.tsx:286 | 手動設定編輯／保存不依賴生成狀態；已存 Summary 直接展示 |
| frontend/src/features/drama-settings/service.ts | 新增本地薄 Adapter，沿用既有 API 型別與命令 |
| frontend/tests/drama-settings-contract.test.mjs | 真正 dramaApi 與替身 fetch 的 HTTP Adapter 合約測試 |
| frontend/tests/drama-settings-mount.test.mjs | 真正 React OutlineStep 與子元件掛載、按鈕、保存、401、刷新及既有任務觀察 |
| backend/tests/test_drama_settings_boundary.py | 真正既有 API router 的 ASGI 合約測試，替身儲存／認證／派發與 Provider |
| docs/LOCAL_UPSTREAM_INTEGRATION_POLICY.md | 架構盤點、隔離邊界、高耦合清單及未來同步策略 |
| docs/FILMPRINT_KNIFE_FIX001_REPORT.md | 本報告 |

本輪 OutlineStep 差異為 +64／-170 行，主要是移除掛載自動派發鏈；完整差異保存於
`.work/real-machine/fix-001/product.diff`。FIX-006 的既有 +8 行屬前輪，並非本輪新增。

## 必要 Gate 與回歸

| 使用者要求 | 結果／證據 |
|---|---|
| 頁面掛載不呼叫 LLM | PASS：React 真實掛載覆蓋 pending／failed／completed／generating；沒有生成 POST |
| 讀取 Summary 不呼叫 LLM | PASS：Adapter GET 合約、Backend ASGI GET；LLM／派發替身若被呼叫即失敗 |
| 讀取設定不呼叫 LLM | PASS：實際開啟項目設定；read 只有 script/project GET |
| 手動保存不呼叫 LLM | PASS：React 保存、Adapter PATCH、ASGI 保存 summary／source／image_style；均未派發 |
| 明確生成才呼叫 LLM | PASS（替身）：React 點擊一次只送一次 POST；ASGI POST 使用既有 dispatch 並保留 task_id；實際 Provider 呼叫由 MockTransport 驗證 |
| Provider 401 不影響載入 | PASS：歷史 failed Summary 可編輯；模擬明確生成 401 後仍可保存，不顯示原憑證錯誤文字 |
| 沒有雲端憑證不偷偷 fallback | PASS：本地 Provider 401／503 MockTransport 各只有一次本地請求；既有已配置雲端的失敗不 fallback 用例亦通過 |
| 原有漫劇必要回歸 | PASS：workflow 導航、分集任務狀態、身份切換佇列及現有 Provider 協定測試 |
| Adapter Contract Tests | PASS：既有 API 的 GET／PATCH／POST 路徑、body、response、task_id、失敗傳遞均驗證；TypeScript 檢查介面相容 |

執行結果：

- Frontend：`node --experimental-strip-types --test tests/drama-settings-contract.test.mjs tests/drama-settings-mount.test.mjs tests/drama-workflow.test.mjs tests/drama-episode-jobs.test.mjs tests/drama-gen-queue-scope.test.mjs`：**8 passed、0 failed**。
- Backend：`python -m pytest tests/test_drama_settings_boundary.py tests/test_openai_text_provider.py tests/test_provider_adapter_protocol.py -q`：**30 passed**。
- `npx.cmd --no-install tsc -b`：exit 0。
- `npm.cmd run build`：exit 0。仍有既有 drama.ts 靜態／動態匯入與 >500 kB chunk 警告，未擴大修改。
- `git diff --check`：通過。

ASGI 測試僅掛既有 router，以替身 auth／storage 驗證資料合約，不連接業務庫；手動保存沒有在真實 UAT 寫入。
Provider 測試使用 httpx.MockTransport；沒有實際 LLM 推論、模型探測或 JIT 載入。
初次本機測試曾因測試 harness 缺 localStorage／I18n／Router 與 catalog shape 而失敗，
修正測試環境後上述最終命令全數通過；沒有為此修改產品其他模組。

## 真實 5173 非生成驗收

入口：`http://127.0.0.1:5173/drama/projects/594`，使用既有合法 UAT admin 的正常登入表單。
單一 Headless Chrome、停用 GPU；所有業務 mutation／生成端點預先攔截，未注入 Token。

六個 Gate 全 PASS：

1. 既有 Summary 正常顯示，即使資料狀態為 pending。
2. 可以打開手動編輯介面，再取消，不保存既有資料。
3. 可以開啟項目設定。
4. 重新整理後再次讀到同一 Summary。
5. 沒有任何生成或業務 mutation 嘗試（blocked_mutations=[]）。
6. 多次真實 GET 的 script 雜湊相同：
   `7943acb9d577a652a9c712e4fde81d45852f6bb7747f36cf794fba9ede77d3ae`。

script/project/episodes/media-models API 均取得正常回應。截圖已視覺核對。
初次瀏覽器定位未匹配繁體「全域性設定」，修正測試定位後完整驗收通過，未修改產品文案。
證據：`.work/real-machine/fix-001/browser-results.json`、`settings-594-after-reload.png`。
Scheduler／Poller／Watchdog 驗收前後皆 disabled，瀏覽器已關閉。

原 #377 的 owner=707 合法登入來源尚未取得，原專案端到端複驗仍 BLOCKED。
本輪使用既有 #594 驗證相同產品路徑，沒有假稱 #377 已完成 owner UI 驗收，也未變更其權限。

## 上游邊界、衝突風險與未測範圍

詳見 `LOCAL_UPSTREAM_INTEGRATION_POLICY.md`。目前只有 origin，真正上游 URL／共同基準待確認；
本輪不能精確宣稱每一行的上游／本地來源。規劃中的 upstream-mirror、integration/upstream-sync
並未建立，也沒有自動同步或覆蓋保護機制被啟用。

最高衝突面：OutlineStep 生命週期、drama API、LLM 路由、TaskRun、Production 回寫與私有媒體接線。
已隔離面：Provider Adapter、engines contract/adapters、Studio integration、新 drama-settings Service。
未來必須經確認上游、三方差異審查、Adapter／權限／持久化相容性 Gate，再批准進本地產品分支；
不能只靠目錄名稱期待自動防覆蓋。

實際生成及 Backend 顯式摘要後續的資產／分集編排標記 **DEFERRED_GENERATION**，沒有執行；
本輪不宣稱模型憑證已修復、不修改 BUG-002 運算來源策略，也不宣稱其他產品缺陷已修復。
沒有執行全量測試、H3／ComfyUI／GPU 操作、重派既有任務或啟動 Scheduler／Poller。

最終工作樹：原有修改及檔案全部保留，FIX-001 留待審核；**不 Commit、不 Push**。
