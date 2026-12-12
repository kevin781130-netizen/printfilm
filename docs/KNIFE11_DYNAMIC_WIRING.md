# KNIFE 11 動態呼叫與瀏覽器驗收

基準 69608167。從 KNIFE 10 的 22 個 REVIEW 呼叫點追到下列用途。傳輸函式可能共用同一條路由，一個函式也可能對應多個方法。backend/tests/test_dynamic_wiring.py 以 Starlette 實際掛載順序核對 36 組方法及範例路徑，不呼叫寫入處理器。

| 呼叫點 | 數量 | 核對結果 |
| --- | ---: | --- |
| 管理端 client、marketplace/api，前台 http、marketplace/api | 4 | 通用傳輸。兩端登入與市場能力讀取實測成功。未遍歷所有下游參數。 |
| 管理端 teams、useAdminTeamQuery | 2 | 團隊列表實測 200，成員、費用、額度與流水按路由核對。未調帳。 |
| WalletMigrationSettings、useTaskEventPage、DashboardPage | 3 | 儀表板統計實測 200。備份 GET 與事件分頁按路由核對。未下載備份。 |
| MarketplaceAdmin、Detail、Workspace | 3 | 審核、檢舉、封鎖、提審、刊登、關閉招募、重試與已讀以路由核對。未執行業務操作。 |
| generationTasks 列表與詳情 | 2 | 瀏覽器讀取列表、舊工具與新任務兩筆同號測試資料，分別命中 tools/runs/1 及 tasks/generations/1，皆 200。 |
| RuntimeStatusPanel | 1 | 開啟模型中心、即時探測與重新掃描實測 200。隔離環境沒有 GPU Hook。 |
| Studio api 素材與串流 | 2 | 素材 GET、來源 POST、事件重播 GET、串流 POST 核對路由。未送出推論。 |
| productionApi 的 get 與 post | 2 | 開啟空專案產線狀態 200。單鏡、重試資格、派發、重試及取消核對路由。 |
| PrintfilmStudioPage 裁切、projectMedia、clientDownload | 3 | 裁切讀取瀏覽器資料 URL，專案素材走 Studio API，其餘由來源網址決定。未實測外部素材、跨域或大檔下載。 |

## 可重現條件

使用隔離 PostgreSQL、臨時管理帳號、Chromium 131 及兩端 Vite preview。啟用 Studio，模擬生成並暫停背景派發。正式建置採同源 API，原前台預覽登入及媒體會話回傳 404。補上 /api 代理後登入 200，會話 204。管理端同步按鈕呼叫成功並正確提示 MODEL_SYNC_CATALOG 未設定，沒有下載權重。實際部署仍須由主機反向代理 /api 與 /static。

前台以表單建立測試畫布。模型中心重新掃描後曾發生 Escape 無法退出，關閉按鈕可正常使用。前端回歸涵蓋 Escape 與已被內層控制項消費的事件。

此輪不含 Windows GPU 實機、真實模型推論與完整逐頁操作，維持暫不封版。

修正後再以 Chromium 操作，重新掃描後焦點位於 BODY，Escape 關閉成功，未經備用關閉按鈕即可開啟影片產線，狀態 GET 回傳 200。前端 22 項定向測試、後端 36 項路由測試與前端建置通過。建置仍有大型 chunk 提示，登入時 passlib 讀取 bcrypt 版本有相容性警告，兩端登入皆成功。
