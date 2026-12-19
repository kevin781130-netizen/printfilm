# PRINTFILM 全平台非生成實機驗收報告

日期：2026-12-11（Asia/Taipei）  
最終狀態：**NON_GENERATION_UAT_INCOMPLETE**（已確認缺陷；不得解讀成全平台 PASS）  
分支：`feat/model-library-bootstrap-20261207`  
開始及收尾 HEAD：`d4a957fa4b7ac8c3f3528706b631deb6278bb889`  
真實入口：Frontend `http://127.0.0.1:5173/`、Admin `http://127.0.0.1:5174/`、Backend `:8000`、Controller `:9100`。沒有另建同源代理。

## 1. 結論與限制

已完成 32 個前端基礎入口、18 個管理端基礎入口的真實瀏覽器巡檢，另操作有效詳情、設定分頁、分集、分鏡、資產、分享邀請、既有成片及權限邊界。這個數字是已走訪的入口數，不等於每個功能的完整驗收數。功能級矩陣與未覆蓋項目見下。

確認的主要問題：Studio 相對 `/static` URL 在 5173 收到 HTML，導致上傳圖片／影片／音訊無法預覽；Presence 因 Redis 錯誤以 1013 關閉且持續重試；管理端圖片運算來源顯示 cloud，實際預設／前端選單卻是 localai-image。漫劇在 pending 狀態掛載時會要求摘要生成，讀取設定與生成流程未充分分離，請求已被驗收攔截器阻止。

未能完整重現原專案 377／592 的擁有者前端流程：兩者屬使用者 707，既有 S7 admin 708 並沒有其專案存取權。已請求合法擁有者憑證來源，收尾時尚未取得；沒有繞過授權、注入 Token、重設密碼或修改權限。#592 的原圖與 DB 引用仍在，並以獨立 #593 在相同 5173 入口重現同類預覽缺陷。不能將 #593 的成功重現寫成已登入 #592 驗收。

數字資產市場由服務端能力開關停用；其內部工作流 BLOCKED。程式碼生影片是外部 `https://fog.printfilm.com/`，不是這組 loopback 服務內的路由；僅核對真實導覽目標，未把本機 UAT 憑證送往外站，外部工作流 NOT RUN。實際 AI 生成與需要恢復任務消費的流程全部 DEFERRED_GENERATION。

## 2. 方法、工程保護與證據

- 使用 Playwright 驅動 Headless Chrome，`--disable-gpu`，一次只有一個活動瀏覽器工作階段，正常表單登入；收尾已關閉本輪自己的瀏覽器。沒有桌面擷取、GPU 測試、關閉其他應用或終止其他 Agent。
- 所有登入資訊從本機既有 UAT 憑證檔讀取；報告、事件及截圖不包含密碼／JWT。API 補查重用正常登入取得的會話，未向頁面寫入或注入 Token。沒有保存 storage_state、Cookie 值或認證標頭。
- 攔截推論／生成／派發／重試／Previs 等請求，並限制非讀取方法僅可寫本輪獨立 UAT 資料；另外允許登入、媒體會話、MCP 唯讀 RPC、唯讀模型探索與估價。
- 初期攔截器過於保守，連 `generate_status` GET 與估價也攔截。17 筆 synthetic 409 中，10 筆是自動摘要生成要求、4 筆是狀態 GET、2 筆是圖片估價、1 筆是影片估價。狀態 GET 與影片估價已放行補驗；圖片估價未補驗，明列 NOT RUN。**這些 409 不是 Backend 的實際錯誤，不列產品缺陷。**
- 操作器有 14 筆 selector／編譯錯誤紀錄，包含角色為 tab/menuitem 的元素、同名按鈕、編輯面板遮擋及腳本語法錯誤；保留原紀錄供查核。最初曾把 PNG 指向 JSON 畫布導入控件，後改用媒體 input。這些操作器錯誤均不當作產品缺陷；功能 PASS 以後續實際成功操作及資料回讀為準。
- 沒有跑單元／全量測試，沒有修改產品原始碼、正式 Provider、Workflow、既有帳號／積分／計費、MAIN；沒有 Commit／Push 或其他 Git 寫入。原三個未追蹤檔原樣保留。
- SQL 只透過 `default_transaction_read_only=on` 執行 SELECT；測試寫入走既有產品 UI/API，不直接改 DB。
- 最後可用 RAM 8.31 GB；已停止瀏覽器驗收，不再追加操作。沒有偵測／診斷 Windows 當機根因。

主要證據目錄：`.work/real-machine/manual-uat-audit/`。其中 `events.jsonl` 記錄時間、URL、方法、HTTP Status、Content-Type、Console 與 WebSocket 事件；每個頁面另有 DOM／控制項快照，必要頁面有 PNG。沒有將「截圖存在」直接當作功能通過。

瀏覽器回應事件共 1547 筆，HTTP 分布：{200: 1419, 204: 84, 206: 8, 401: 2, 403: 3, 404: 14, 409: 17}。未觀測到 HTTP 5xx 或未捕捉的頁面 JS exception；401／403／404 分別按認證、scope 與素材存取契約判斷。200 HTML 的失效媒體仍判 FAIL，並非只看狀態碼。

狀態語意：PASS 僅限該列寫明的實際驗證範圍；FAIL 有重現證據；BLOCKED 有環境／授權／政策前提未滿足；NOT RUN 未執行；DEFERRED_GENERATION 可能觸發模型／派發／生成而禁止執行。

## 3. 前端基礎入口矩陣

本表的「讀取 PASS」代表頁面、實際資料請求及列明的互動，不包含該頁生成、支付、發布或破壞性操作。詳細資料：`frontend_route_matrix.json` 及相應 `front_*.json`。

| URL path | 狀態 | 實際範圍／回應 |
|---|---|---|
| `/` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/method` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/templates` | PASS | 真實模板資料及套用導航至 /studio/new?template=anim_3d；未點生成 |
| `/tools/video` | PASS | 模型／解析度選單、輸入提示詞與安全估價 HTTP 200；創作未點擊 |
| `/tools/image` | PASS | 載入目前可用模型／選項與歷史；沒有執行生成，圖片估價另列 NOT RUN |
| `/tools/audio` | PASS | 載入目前可用模型／選項與歷史；沒有執行生成，圖片估價另列 NOT RUN |
| `/tasks` | PASS | 真實任務歷史與目前狀態，未取消／重試／恢復六筆舊任務 |
| `/assets` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/help` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/contact` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/terms` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/privacy` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/settings` | PASS | 帳號資料讀取、語言切換；既有帳號修改與註銷禁止執行 |
| `/teams` | PASS | 舊書籤導向 /settings?tab=team；不代表獨立團隊功能恢復 |
| `/teams/join` | PASS | 舊書籤導向 /settings?tab=team；不代表獨立團隊功能恢復 |
| `/team-invitations` | PASS | 舊書籤導向 /settings?tab=team；不代表獨立團隊功能恢復 |
| `/pricing` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/history` | PASS | 列表讀取、無匹配搜尋及清除搜尋；歷史與畫布另有實際後續操作 |
| `/studio/new` | PASS | 畫風、已有文案、模型／比例／清晰度介面；生成文案及分鏡未執行 |
| `/studio` | PASS | 列表讀取、無匹配搜尋及清除搜尋；歷史與畫布另有實際後續操作 |
| `/drama` | PASS | 列表讀取、無匹配搜尋及清除搜尋；歷史與畫布另有實際後續操作 |
| `/canvas` | PASS | 列表讀取、無匹配搜尋及清除搜尋；歷史與畫布另有實際後續操作 |
| `/drama/assets` | PASS | 真實導覽、資料載入與控制項檢視；API 正常回應 |
| `/payments/return` | PASS | 缺少付款交易時的回傳介面；沒有建立付款，不能代表支付成功 |
| `/canvas/join` | PASS | 缺少邀請時顯示明確提示；有效邀請另在獨立 #593 實測 |
| `/marketplace` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/recruits` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/works/new` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/from-printfilm` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/mine` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/authorization` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |
| `/marketplace/recruits/new` | BLOCKED | 服務端 MARKETPLACE 能力未啟用，畫面明確顯示尚未啟用；未變更開關 |

### 前端動態路由與功能級驗收

| 功能／URL | 狀態 | 步驟、Expected／Actual 與資料流 |
|---|---|---|
| 正常登入／退出 | PASS | S7 admin、UAT A、UAT B 均經表單登入；退出後存取 /tasks 導向 /auth；沒有改帳號 |
| 個人設定／權限／積分 | PASS | /auth/me、wallet 讀取正常；顯示既有積分；普通使用者管理 API／MCP 403；不測改密碼／調帳 |
| 中英文與持久化 | PASS | 點 EN、重新整理仍英文、改回中文；`language_persistence.json` |
| 開始創作與導覽 | PASS | 打開創作入口，模板套用到正確建立頁；舊 /drama/dramas 及 /teams/1 書籤另核對 |
| 漫劇建立 #594 | PASS | UI 建立→POST /api/drama/projects 200→專案列表／詳細頁／DB 可回讀；自動摘要要求被阻止 |
| 漫劇搜尋／篩選 | PASS | 真實搜尋無匹配字串→列表變化與 API GET；清除恢復 |
| 原專案 #377 全域設定 | BLOCKED | admin 708 對 owner 707 的前端 API 404；歷史錯誤與管理端詳情可唯讀核對；未冒用 owner |
| 獨立 #594 全域設定純讀 | FAIL | API 可讀手動存入 summary；pending 狀態頁面掛載卻要求 script_summary，UI 僅顯示生成錯誤而不顯示已有 summary；見 BUG-001 |
| 整劇創意編輯及儲存 | PASS | #594 正常編輯介面輸入標記並儲存→PATCH /api/drama/scripts/594 200→API 與 SELECT 都讀到標記 |
| 專案設定／畫幅 | PASS | #594 UI 選 16:9→PATCH /api/drama/projects/594→DB params.aspect_ratio=16:9→分鏡頁反映 16:9 |
| 解析度選項 | PASS | 真實本機 H3 可用 480p／720p；只讀／選項檢視，未生成素材 |
| 分集管理 | PASS | 手動內容以既有純規則 seed_from_script API 建立 episode 1，UI 列表及前後台詳情讀取一致；不是 AI 生成 |
| 分鏡管理／提示詞儲存 | PASS | /drama/projects/594/episodes/1/canvas，選取片段、修改提示詞、儲存、刷新與 API／DB 回讀標記；fragment 1 |
| 分鏡模型選單 | PASS | /episodes/1 顯示本機 sd.cpp 模型、比例與解析度；沒有執行生成 |
| 角色／場景／道具 | PASS | 透過既有 API 建立 #594 的 33／34／35；UI 各分類顯示，管理端資產詳情與 DB 一致。此列不等於所有資產表單欄位全測 |
| 音色介面 | PASS | 音色分類與新增入口存在、空資料狀態正確；未生成音色 |
| 音色綁定／上傳／播放全流程 | NOT RUN | 本輪未建立可用音色 fixture，未完成選取／上傳／綁定；音色合成另行延後 |
| 原 Project 592 | BLOCKED | 權限不足；原 asset 29、實體 PNG、Canvas v8 引用保留；同環境用 #593 重現 |
| Studio UI 建立／重新開啟 #593 | PASS | 表單建立、GET info／canvas、重新整理與 SQL 回讀成功 |
| Studio 文本節點／寫作要求草稿自動儲存 | PASS | 實際編輯 `UAT audit text persistence 20261211`，保存欄位是 data.writingPrompt；PUT canvas、刷新、DB marker=true |
| Studio 文本正文／富文字編輯 | NOT RUN | 最後核對發現操作器定位到寫作要求，而非 data.text 正文；不把 writingPrompt 持久化冒充正文編輯 PASS。瀏覽器已收尾，未重啟補跑 |
| Studio 圖片／影片／音訊節點建立 | PASS | UI 選檔上傳三種素材→各 POST 200→assets 30／31／32→canvas v13 中節點存在 |
| Studio 私有媒體預覽／播放／拖曳 | FAIL | 真實 5173 節點 src 收到 200 text/html；圖片 naturalWidth=0、影音 readyState=0；見 BUG-006。不能用 8000 補查代替此列 PASS |
| Studio 畫布／故事板切換 | PASS | 已有三種媒體與文本在故事板分類中可見，切回畫布；`studio_storyboard.json` |
| Studio 分類框／編排節點建立 | PASS | 實際菜單建立 group／compose；DB 最後 6 nodes：group、image、video、audio、text、compose |
| Studio 拖曳與縮放 | PASS | 最後使用連續滑鼠事件，圖片由 (90,130) 移至 (182,219) 並落 DB；放大／縮小實際 transform 改變。前兩次操作器未成功不算產品 FAIL |
| Studio 節點連線 | PASS | 實際拖 source handle→video target，API／DB 保留一條 image→video edge |
| Studio 複製／刪除 | PASS | Ctrl+D：6→7 nodes，Delete：7→6，確認後 API 回讀 |
| Studio Undo／Redo | PASS | 6→5→6 nodes，API 回讀；`studio_undo_redo_verified.json` |
| Studio 預設模型／新節點選擇 | PASS | 影片／圖片只列目前 available 模型，文字讀 agent/config 邏輯別名；沒有應用全站路由變更 |
| Studio 圖片估價 | NOT RUN | 2 次自動估價被初期 mutation guard 攔截，未補驗；不列為 Backend 409 缺陷 |
| Studio 編排匯出介面 | PASS | 0 片段明確要求至少 2 個影片；只測介面及前置條件；實際合成未執行 |
| Studio 畫布包匯出 | PASS | UI 匯出並下載 `audit_canvas_export.json`（1512 bytes，當時的 4 節點版本）；不是影片／專案 ZIP 全鏈驗收 |
| Studio 生成歷史／完整下載入口 | NOT RUN | 舊任務在 /tasks／tools 歷史已讀；Studio 專用歷史抽屜及所有下載變體沒有逐項完成 |
| 分享／邀請／我參與的 | PASS | #593 邀請→UAT B 正常登入接受→is_owner=false、媒體 200、非分享 #592 仍 404→我參與的可見；最後撤銷邀請並移除新增成員 |
| 協作即時連線 | FAIL | WebSocket 1013，持續退避重連；沒有把單人畫布儲存成功誤寫成協作成功 |
| AI短影片既有完成專案 /studio/2 | PASS | UAT A 正常登入，可讀六鏡、完成成片、創作設定；未修改舊專案 |
| /studio/2/style | PASS | 舊 URL 正確導向 /studio/new?project=2，設定可讀；沒有儲存／重新生成 |
| /studio/2/editor | PASS | 編輯器真實讀取與素材介面；未對既有使用者成片做修改 |
| /studio/sessions/:sessionId | NOT RUN | 本輪沒有合法既有 session fixture；未為補測啟動新 AI 創作流程 |
| 既有成片預覽／播放／拖曳 | PASS | /history UI 預覽 p2/final.mp4，readyState=4、38.791667s，播放成功、seek 10 秒，無 media error |
| 既有成片下載 | PASS | UI 下載 2698956 bytes；SHA256 `ebbcb594d3be6b6d2e2fd1a530bb595d2bb59bc1b2619db4738f1595911b9e87` 與原片完全一致 |
| 批次 ZIP／其他匯出變體 | NOT RUN | 本輪未完成實際批次 ZIP、含 H3 ZIP 或所有匯出入口；不沿用舊報告宣稱本輪 PASS |
| 數字資產庫 | PASS | 真實 API／分類介面及空資料／搜尋狀態；私人媒體來源驗證另列；不代表全部資產操作全測 |
| 定價／幫助／條款／聯絡 | PASS | 真實導航及資料讀取；沒有發起支付、購買或外部訊息 |
| 程式碼生影片 | NOT RUN | 導覽明確指向外部 fog.printfilm.com；外站登入與工作流未測，未發送 UAT 密碼到該站 |
| 數字資產市場全部交易／發布流程 | BLOCKED | enabled=false，未改正式能力開關 |
| 所有實際 AI 按鈕、生成後同步與重試 | DEFERRED_GENERATION | 包含 LLM、T2I/I2I/T2V/I2V、音訊、Previs、Workflow run、真實 Dispatch；均未點擊執行 |

## 4. 管理端完整入口矩陣

各頁均經 `http://127.0.0.1:5174/login` 正常登入後走訪，主列表與相應 API 有回應。頁面 PASS 不涵蓋被禁止的正式資料修改。

| path | 狀態 | 實際互動與邊界 |
|---|---|---|
| `/` | PASS | 控制台及統計 GET 200 |
| `/users` | PASS | 使用者列表搜尋、清除搜尋、開啟編輯／調帳介面；未儲存角色／積分／密碼 |
| `/teams` | PASS | 歷史團隊列表／搜尋可讀，0 筆；不是恢復已停用的使用者團隊功能 |
| `/orders` | PASS | 真實訂單列表與欄位，0 筆；未建立訂單 |
| `/adjustments` | PASS | 調帳記錄介面，0 筆；不送出調帳 |
| `/finance` | PASS | 點近 14 日→/api/admin/finance/daily?days=14 HTTP 200，圖表／列表更新 |
| `/projects` | PASS | 科普專案列表與狀態可讀；不修改既有專案 |
| `/drama-projects` | PASS | 列表 GET 200；另開 377 與本輪 594 詳情 |
| `/drama-assets` | PASS | 全站列表、篩選欄位、33 詳情；非本人私有縮圖 404 按現有授權契約處理，不當作越權漏洞 |
| `/drama-episodes` | PASS | 列表 GET 200；本輪建立後另測 episode 1 詳情 |
| `/drama-fragments` | PASS | 列表 GET 200；本輪建立後另測 fragment 1 詳情 |
| `/works` | PASS | 作品審核列表搜尋可讀，0 筆；無合法待審 fixture，未執行審核 |
| `/marketplace` | BLOCKED | 市場能力停用，後台顯示停用狀態；不測啟用／交易管理 |
| `/templates` | PASS | 實際模板列表、搜尋與清除搜尋；不改正式模板 |
| `/queues` | PASS | 真實 63 筆任務、搜尋、租約／Hook 記錄；不重試／取消／派發 |
| `/engines` | PASS | Controller 可連線、Hook Token 驗證通過、profiles／版本／路徑／來源；僅開執行與測試介面，不點模型載入、推論、測試連線 |
| `/workflows` | PASS | 自訂已核准停用 v1.0.0、內建 templates、詳細 anchors／參數／依賴；不改版本／審核／啟用 |
| `/settings` | PASS | 模型、執行參數、OSS、支付計費、站點工具分頁；LM Studio 讀取 /models 取得 10 候選；未加入或儲存任何模型／設定 |

| 管理端細項 | 狀態 | 證據／未執行原因 |
|---|---|---|
| /drama-projects/377 | PASS | 管理員正式詳情 API 可讀歷史狀態；不代表 admin 可進入 owner 的前端畫布 |
| /drama-projects/594、/drama-assets/33、/drama-episodes/1、/drama-fragments/1 | PASS | 與 UAT 建立資料相符，頁面及 Backend 詳情回應正常 |
| /drama-assets/31、/drama-assets/32 | NOT RUN | 同類詳情未逐一操作；主列表與媒體 API 有驗證 |
| /teams/:teamId | NOT RUN | 歷史團隊 0 筆，沒有有效 fixture；不建立已停用團隊 |
| 財務／訂單逐筆詳情及匯出 | NOT RUN | 沒有相應有效資料／未完成所有匯出變體，不用空列表替代逐筆驗收 |
| 手動調帳、修改帳號／密碼、正式 Provider、運算來源 Apply | BLOCKED | 使用者明確禁止變更；僅查介面與契約，不宣稱寫入端到端 PASS |
| Workflow 新版本／審核／啟用／停用 | BLOCKED | 正式 Workflow 不可改；已驗證現有版本詳情，沒有新建測試 Workflow |
| MCP 管理頁 | NOT RUN | 現有 Admin router 無專用 MCP 設定頁；既有 /api/admin/mcp 接口另有完整非生成驗收 |
| Engine 載入／卸載／測試連線／推論 | DEFERRED_GENERATION | 可能載入模型或改動其他 GPU 工作，未點擊 |

## 5. BUG-001～BUG-006：重現、根因與建議

### BUG-001 — 全域性設定 LLM 401／讀取與生成耦合（P1）

**結果：歷史 401 已證實；原 #377 owner UI BLOCKED；自動生成要求及設定顯示耦合在 #594 重現 FAIL。**

- 歷史 TaskRun 280～285 都是 script_summary failed，error_message 同時包含 `401` 與 `dummy`；478 是另一種失敗，不含這兩個字串。這是唯讀 DB 證據，不是本輪發出 LLM 後得到的 401。
- 原 #377 owner=707、summary_status=failed、summary 為空；S7 admin 前端正常 404。管理端 /drama-projects/377 可讀概要。沒有以管理員身分偷渡 owner 的前端權限。
- `GET /api/drama/scripts/{id}` 本身只讀資料庫，沒有 LLM；`openSummaryModal()` 也只是切換 modal state。真正會要求 LLM 的位置是 OutlineStep 掛載 pipeline：pending 狀態會呼叫 runSummary。#594 建立及重新進入時共攔住 10 筆這類要求。
- 對獨立 #594 經既有 API 保存 summary 後，GET 仍可讀；但 UI 依 `summary_status === completed` 才展示／編輯設定，pending／失敗會導向生成錯誤。不能把狀態旗標或 LLM 可用性當成讀取已存內容的前提。
- 現在 routing 預設是本機邏輯模型，binding 也在 LM Studio；**沒有證據證明現在仍把請求送到 OpenAI 公網**。歷史 dummy 的原始注入位置、當時環境與路由優先順序沒有完整快照，不能用目前配置反推其唯一來源。
- `llm_client` 先解析 managed route，無 route 時存在 legacy environment 路徑與 OpenAI 預設 URL；這是可讀的風險路徑，不代表本輪實際命中。文字路由／雲端 fallback 的運行結果因禁止推論而延後。
- 上游錯誤 body 被直接併入 RuntimeError，再以 str(exc) 保存與展示。現在證據是 dummy；沒有觀測到真實 Key 外洩，但這條路徑有洩露上游敏感內容的風險。

位置：`frontend/src/pages/drama/OutlineStep.tsx:98,135,268,302,563,621`；`backend/app/api/drama/scripts.py:32`；`backend/app/services/drama/jobs.py:242,250`；`backend/app/services/drama/llm.py:95`；`backend/app/services/llm_client.py:49,58,76`；`backend/app/services/openai_text_provider.py:100`。

建議：將設定讀取／手動保存與生成 pipeline 分離；頁面掛載不代表同意推論；已存 summary 可獨立於生成狀態閱讀。Managed route 無效時明確報錯，禁止意外落入未配置的 legacy；錯誤只保存經脫敏的代碼／訊息。修復後先重測非生成讀取，再另行批准生成測試。

證據：`db_final_readonly.json`、`admin_project377.json`、`drama_created_pipeline_guard.png`、`drama_global_settings_manual.png`、`drama_script_manual.json`、`events.jsonl` 的 blocked_request。

### BUG-002 — 本機／雲端來源與模型選單連動（P2；強制本機政策尚未成立）

**結果：來源 metadata 不一致已確認 FAIL；實際切換／派發禁止，未聲稱已驗證。**

目前真實值：

| 項目 | 實際值 |
|---|---|
| 影片 selection | local，profile minimax-h3-fl2va-sd-cpp-controller |
| 影片 default | local-video:sd-cpp-local |
| 圖片 selection | cloud，profile_id=null，updated_at=null |
| 圖片 default | localai-image:minimax-h3-image |
| Studio／漫劇／AI短影片 | 目前可用圖片、影片選單是對應本機模型 |
| TokenFree | enabled，但沒有 Key／模型；雲端媒體 unavailable |
| 舊系統設定模型區 | 顯示 image/video 0 個啟用、無可用預設，與引擎頁／前端本機 catalog 不一致 |

根因：引擎 selection 沒有資料時 `store.get_selection` 直接回 cloud，與 routing default 是兩份狀態。`set_compute_source` 做的是應用 profile、改 default_models、保存 selection；不是強制所有請求只能來自該類來源。路由器會優先解析明確指定的 model_id。Studio 還保存瀏覽器節點預設，舊節點也可保留既有 modelId。

目前雲端媒體因 unavailable 被前端過濾，沒有觀測到自動雲端呼叫。這不等於「本機模式」已提供後端強制零雲端保證；有雲端配置時的切換同步、既有節點刷新、明確 model_id 的約束與真正派發均未實測。

位置：`admin/src/pages/engines/ComputeSourceCard.tsx:21,43,71`；`backend/app/services/engines/store.py:99`；`backend/app/services/engines/service.py:246,293,304`；`backend/app/services/logical_model_router.py:51`；`frontend/src/features/printfilm-studio/workspacePreferences.ts:8`；`frontend/src/features/printfilm-studio/WorkspacePanels.tsx` DefaultModelPanel；`frontend/src/pages/GenerationPage.tsx:85,248`。

建議：統一 selection 與有效 routing 的單一事實來源；沒有 selection 時推導有效 default，不能假設 cloud。若產品要「強制本機」，另做伺服器端來源政策，校驗所有入口／明確 model_id／既有節點，UI 顯示實際 upstream 與費用來源；不要僅改預設模型就宣稱零付費雲端風險。

證據：`admin_engines.json`、`engine_safe_summary.json`、`routing_safe_summary.json`、`media_models.json`、`studio_defaults.json`、`tool_video_model_options.json`、`admin_lmstudio_discovery.json`。

### BUG-003 — 已停用團隊 UI 殘留（分享本體 PASS；文字 P3）

獨立組織團隊空間已停用，不等於畫布專案分享被停用。API 的停用訊息本身要求改用畫布邀請；`sharing.py`／`ProjectSharePanel` 保留專案成員和邀請契約。#593 的邀請接受、成員媒體 200、跨專案 404、我參與的列表及 owner 移除都已操作成功，故不能將「我參與的」與分享入口整批當作失效 UI。

新發現 **NEW-001（P3）**：帳號註銷提示仍寫「先轉讓或刪除名下團隊」，與停用獨立團隊後的產品用語不清楚；管理端團隊頁也仍談「團隊消費」。管理端歷史查詢可合法保留，應明確標為歷史；不建議刪掉有效專案分享。

位置：`frontend/src/pages/drama/DramaListPage.tsx:264,270,327`；`frontend/src/features/printfilm-studio/ProjectSharePanel.tsx:28`；`frontend/src/features/printfilm-studio/ProjectInvitationPage.tsx`；`backend/app/printfilm_studio/sharing.py`；`backend/tests/test_team_retirement_contract.py:1`；`frontend/src/pages/settings/CloseAccountCard.tsx` 及相關 i18n 文案。

證據：`sharing_created.json`、`sharing_member_access.json`、`sharing_joined_filter.json`、`sharing_member_confirmed.json`、`sharing_cleanup.json`。本輪新邀請已 revoked、新成員已移除；未變更使用者帳號角色。

### BUG-004 — 協作連線持續重連（P2）

**結果：FAIL。** #593 真實畫布右上顯示重連。URL 是 `ws://127.0.0.1:8000/api/printfilm-studio/projects/593/presence`，不是 Vite 靜態代理的 WebSocket。短時間採樣關閉碼均為 **1013**，例如開頁後約 2.8、5.3、8.3、12.3 秒；會持續退避重試。

後端只有 RedisError 分支關閉 1013，故根因定位在 Redis subscribe／讀寫依賴路徑；尚不能僅憑此區分 Redis 沒啟動、連線設定、認證或其他 Redis 錯誤。Presence 是仍有效的專案協作功能，不是因「舊獨立團隊已停用」就不應存在。單人畫布 PUT 與 DB 儲存仍正常。

重試是 500ms 起、上限 10 秒的退避，並非每幀風暴；但沒有總次數／時間上限，在此環境會無限維持。沒有據此宣稱記憶體洩漏或 Windows 當機根因。

位置：`frontend/src/features/printfilm-studio/collaboration.ts:26,41,63,71`；`frontend/src/features/printfilm-studio/canvas/CollaborationOverlay.tsx:13`；`frontend/src/features/printfilm-studio/PrintfilmStudioPage.tsx:150`；`backend/app/printfilm_studio/presence.py:53,108,168`。

建議：UAT readiness 明確檢查 Presence 所需 Redis；不可用時清楚降級為單人模式，限制持續重試並提供手動重連；不要啟用模型或修改無關 GPU 設定來處理此問題。

證據：`presence_close_codes.json`、`studio_uploaded593.png`、`events.jsonl`。本輪未修 Redis 或產品。

### BUG-005 — LM Studio 模型清單同步（目錄查詢 PASS；更換後自動同步 BLOCKED）

`lmstudio-local:qwen9b` **不是原始碼寫死的推論 ID**，是管理端保存的邏輯模型別名。目前實際 binding 為：

`lmstudio-local:qwen9b` → channel `lmstudio-local` → upstream `deepseek-v4-pro-qwen3.5-9b-uncensored-heretic.gguf`。

該 upstream 確實在 LM Studio 唯讀 `/v1/models` 的 10 個候選中。不能因別名 qwen9b 不在 upstream 清單就判定模型不存在。Studio agent/config 讀取已保存 logical_models，不會自動將 LM Studio 所有候選變成可選模型；管理端「讀取 /models」可取得目錄，但需要另行選取並儲存才會修改 routing。

本輪沒有切換／載入 LM Studio 模型，沒有儲存渠道，因此「更換模型後是否自動更新」與「上游模型真的缺失時的生成錯誤／fallback」未實測。路由契約對明確文字模型使用獨立 binding；未發現本輪雲端 fallback 請求，不能把這寫成所有失敗情境已驗證。

P3 建議：預設模型 UI 同時顯示別名及 upstream，區分「目錄中存在」「已載入」「生成能力已驗證」，並提供不會 JIT 載入的刷新／缺失提示。自動同步是否為需求缺陷需產品確認，不應自動修改正式路由。

位置：`backend/app/printfilm_studio/agent/routes.py:61`；`admin/src/components/settings/UniversalTextProvidersPanel.tsx:101`；`backend/app/api/admin/settings.py:214`；`backend/app/services/logical_model_router.py:51`；`backend/app/services/local_text.py:19,73`。證據：`logical_model_bindings.json`、`lmstudio_model_inventory.json`、`admin_lmstudio_discovery.json`。

### BUG-006 — Studio 上傳素材無法預覽（P1）

**結果：在 #593 同環境重現 FAIL；原 #592 owner UI BLOCKED，原產物與引用存在。**

步驟：從 5173 正常登入→建立獨立 #593→媒體上傳控件選 PNG／MP4／MP3→節點出現→等待自動儲存→F5→仍無預覽。Expected 是三種媒體可顯示／播放且刷新持久；Actual 是 filename／節點持久但媒體無法解碼。

| 資料路徑 | HTTP／內容 | 結果 |
|---|---|---|
| POST /api/printfilm-studio/projects/593/canvas/assets/upload | 三次 200 JSON | assets 30、31、32 建立成功 |
| PUT /api/printfilm-studio/projects/593/canvas | 200 JSON | 節點與 URL 持久化 |
| 5173/static/generated/p593/studio_*.png/mp4/mp3 | **200 text/html** | Vite SPA fallback；不是正確媒體；圖寬 0、影音 readyState=0 |
| 同一檔案 8000/static/...，owner Cookie | 200 image/png／video/mp4／audio/mpeg | 位元組／SHA 與上傳來源一致；不是檔案損壞 |
| 同一檔案無 Cookie／Bearer | 401 | 正常拒絕匿名 |
| 未分享的普通使用者 | 404 | 正常跨使用者隔離 |
| 有效分享成員 | 200 | 正常專案分享權限 |

Cookie 實測：pf_media、HttpOnly、Path=/、SameSite=Lax、domain=127.0.0.1。8000 HEAD 原始標頭：Access-Control-Allow-Origin=`http://127.0.0.1:5173`、Allow-Credentials=true、Cache-Control=private,no-store、正確 image/png。先前 JS fetch 讀不到未 expose 的 CORS response header，**不是 CORS 缺失證據**；瀏覽器跨埠 fetch 本身成功。

根因是 frontend/vite.config.ts 沒有 /static proxy，節點又直接用相對 src。後端 GuardedStaticFiles、Cookie、實體檔案及 DB 引用對本輪測試有效。Admin Vite 有 /static proxy；非 owner 的 admin 縮圖 404 是同一授權契約，不得當作越權失敗。

#592 原圖：asset 29，實體檔仍在 `backend/private_media/p592/`，1757233 bytes，SHA256 `0b3a6e5f6abf40262a19a2c5cd3be91633b06e1a42d6616578dff64532fac4a6`；Canvas version=8，原圖引用仍存在、updated_at 未被本輪改寫。本輪沒有以其他代理環境讓它看似通過。

位置：`frontend/vite.config.ts:5`；`frontend/src/features/printfilm-studio/canvas/StudioNodeCard.tsx:83,188`；`frontend/src/lib/mediaUrl.ts`；`frontend/src/lib/mediaSession.ts:14`；`backend/app/services/private_media.py:235,266`；`backend/app/printfilm_studio/integration/assets.py`；對照 `admin/vite.config.ts`。

建議：沿用真實 5173 UAT 契約修正 /static 接線，或集中把媒體 URL 正確解析至 API origin，保留私有 Cookie／Range／授權。修復後必須在原 BAT→5173 下重測圖、影、音、刷新、owner／member／他人／匿名，不能再用臨時同源代理替代。

證據：`studio_uploaded593.png`、`studio_reloaded.png`、`private_media_owner_cors_hash.json`、`private_media_cors_headers.json`、`media_cookie_metadata.json`、`project592_file_readonly.json`、`db_final_readonly.json`。

## 6. 前後端接線審計

| 接線 | 狀態 | 實際證據 |
|---|---|---|
| 表單登入→auth/login→me | PASS | HTTP 200、正式頁面狀態改變；Token 不落報告 |
| 漫劇建立→projects→列表／DB | PASS | #594 實際建立、角色／場景／道具關聯與管理詳情一致 |
| 創意／專案參數／分鏡編輯→保存 API→重新讀取／DB | PASS | source marker、aspect_ratio=16:9、fragment marker 均持久 |
| Studio media upload→asset→canvas PUT→DB | PASS | 3 媒體、6 節點、1 edge，canvas v13，刷新保留 |
| Studio canvas URL→5173 static→私有媒體 | FAIL | API 保存有效但 Vite 回 HTML，核心前後端接線錯誤 |
| Presence WebSocket→Redis | FAIL | 1013，應用可儲存但協作依賴不可用 |
| 模型來源→default→各前端選單 | FAIL | 管理端 source metadata 與有效 default 不同；本輪沒有更動來源驗證全部同步 |
| 影片安全估價 | PASS | POST /api/tools/estimate 200，UI 顯示站點未開啟計費／本次不扣費；沒有 TaskRun 增加 |
| LM Studio 模型探索 | PASS | 管理端 discovery POST 本質只讀目錄，取得 10 候選；沒有儲存配置或推論 |
| 分享→邀請接受→scope→私有素材 | PASS | 新增／接受／撤銷／移除都限 #593；成員 200、外部 scope 404 |
| 既有成片→預覽／Range／下載 | PASS | 8000 絕對 URL 可播放、seek、下載 hash 一致 |
| 假資料／Mock | PASS | 本輪用實際 PostgreSQL／HTTP／檔案／影片；沒有用假 response 冒充成功。guard synthetic 409 已分離；不能據此宣稱掃盡所有 Mock 程式碼 |
| 重複派發與真正 failover | DEFERRED_GENERATION | 沒有送生成任務；不能以讀取合約代替真實派發安全驗收 |
| HTTP 舊路由 | PASS | 已走訪入口未觀測非預期舊 API 5xx；舊 team／drama／style 書籤依契約導向；未覆蓋全部歷史 URL |
| 未接後端的所有按鈕／所有 API 無 UI 入口 | NOT RUN | 這不是可由有限樣本證明不存在的全稱；已記錄 MCP 無專用 Admin 頁、外站程式碼入口及本輪具體接線問題 |

安全拒絕與人工攔截不算產品缺陷。401／403／404 的 scope 證據見 `regular_user_boundaries.json`、`mcp_anonymous.json`、`mcp_cross_scope.json`。未發現可確認 P0 的未授權資料讀取；這不等於滲透測試或安全完整保證。

## 7. MCP 非生成驗收

| 項目 | 狀態 | Actual |
|---|---|---|
| initialize | PASS | 真實 /api/admin/mcp HTTP 200、協議 2025-06-18 |
| tools/list | PASS | 18 個工具及 schema／readOnlyHint／writePermitted；沒有因工具列出就執行 |
| ping | PASS | HTTP 200、JSON-RPC result |
| discover_models | PASS | 真實模型 metadata，無憑證 |
| get_provider_capabilities | PASS | 既有策略與 Adapter 能力 metadata，無生成 |
| check_model_adapter | PASS | 查詢契約有回應；未知 architecture 的 ADAPTER_REQUIRED 不等於模型可推論 |
| get_gpu_lease_status | PASS | registry 狀態可讀，沒有 GPU 工作由本輪派發 |
| get_production_status (#593) | PASS | 合法 scope 200、isError=false |
| 匿名認證 | PASS | HTTP 401 |
| 普通使用者 | PASS | HTTP 403，管理員限定 |
| 專案 scope | PASS | admin 708 對未授權 #592 查詢 403 MCP_PROJECT_FORBIDDEN |
| 預設唯讀 | PASS | tools/list 的寫工具 writePermitted=false；未調用寫工具來試拒絕，避免違反本輪禁止項 |
| 生成／取消／重試／Previs／QC 工作流 | DEFERRED_GENERATION | 不調用；本輪連 evaluate_shot_qc 都沒有呼叫 |

證據：`mcp_initialize.json`、`mcp_tools.json`、`mcp_ping.json`、`mcp_readonly_results.json`、`mcp_anonymous.json`、`mcp_cross_scope.json`、`regular_user_boundaries.json`。

## 8. 獨立 UAT 寫入與清理收據

只建立本輪資料，全部保留供人工複核，未刪除使用者既有內容：

| 類型 | ID／狀態 |
|---|---|
| Studio 專案 | 593，UAT-AUDIT-20261211-非生成畫布，owner 708 |
| Studio 上傳資產 | 30 PNG、31 MP4、32 MP3，fixture 來自既有 fx_storage 小型檔案 |
| 漫劇專案 | 594，初始 UAT-AUDIT-20261211-非生成漫劇，手動 summary 後題名 UAT-AUDIT 手動設定 |
| 角色／場景／道具 | 33／34／35，所屬 594 |
| 規則分集／分鏡 | episode 1／fragment 1，所屬 594；純規則建立，不是 LLM |
| 分享邀請 | 559f5c6e-758a-4c18-8368-8289ebd40cc6，最後 revoked；不保存／公開 token |
| 本輪新增成員 | user 710 曾加入 593，測試後由 owner 移除；原帳號未修改 |
| 生成任務 | **0 筆由本輪建立／派發**；本輪較早的 SQL baseline 與最終均 63 筆、max TaskRun 478 |

最終 DB 確認：593 canvas v13、6 nodes、1 edge、writingPrompt marker=true；594 source UI marker=true、params.aspect_ratio=16:9；fragment 1 prompt UI marker=true。`db_final_readonly.json` 的 read_only=on。

原六筆任務保持：324／325／473／475 awaiting_poll，471 cancel_requested，477 pending。沒有重試、取消、重排或恢復 Scheduler／Poller。最後 health enabled=false、scheduler/poller/watchdog 均 disabled；瀏覽器已退出，原 UAT 服務保留運作。

## 9. 封版阻塞、風險與後續修復順序

1. **P1 BUG-006**：必須修正真實 5173 的媒體接線，否則 Studio 匯入及預覽核心流程不可用。
2. **P1 BUG-001**：純讀設定與掛載 pipeline 的生成要求要分離；既有保存內容應可不依賴生成讀取；上游錯誤要脫敏。原 377 owner UI 復驗仍缺合法登入。
3. **P2 BUG-004**：釐清 Redis 依賴與降級／重試；協作功能目前不可用，但單人資料保存正常。
4. **P2 BUG-002**：來源／預設／舊設定頁／前端各 catalog 的事實來源一致化；「強制本機」需明確的後端政策，不以預設值代替。
5. **P3 NEW-001／BUG-005 易用性**：移除或澄清停用團隊的過期文案；文字模型顯示 alias→upstream 與同步方式。

未確認 P0；原始 LLM 錯誤回傳有敏感資料風險但本輪只證實 dummy。未修改正式設定來測付款／雲端／Workflow，也沒有以正常權限拒絕冒充缺陷。

## 10. 未能測試／延後清單與驗收停止點

| 項目 | 狀態 | 原因／下一個前提 |
|---|---|---|
| 原專案 377／592 owner 前端完整重現 | BLOCKED | 缺 owner 707 合法登入來源；保留原資料、不改權限 |
| 本機／雲端實際來源切換後的全入口刷新 | BLOCKED | 本輪禁止修改正式 Provider／運算來源；需獨立設定 fixture 或後續批准 |
| LM Studio 更換實際模型後同步、模型缺失運行行為 | BLOCKED | 不得更動其他模型工作／觸發 JIT；只查 /models 及保存 binding |
| 市場發布、購買、審核、招募、授權函工作流 | BLOCKED | 市場 disabled；沒有改正式開關或造交易 |
| 既有帳號資料保存、密碼修改／重設、註銷、調帳、支付 | BLOCKED | 明確禁止變更；只讀介面，不虛構端到端成功 |
| Workflow 新建／新版本審核／啟用 | BLOCKED | 本輪未建立獨立 Workflow fixture，且不可改既有 Workflow |
| 外站程式碼生影片 | NOT RUN | fog.printfilm.com 非此組本機 UAT、未驗證外站帳號／資料政策；僅查導覽 href |
| 創作 session bridge、歷史團隊逐筆詳情 | NOT RUN | 無合法 fixture，不用隨機無效 ID 替代 |
| 圖片估價、音色上傳／綁定、文本正文富文字編輯、Studio 歷史抽屜、所有 UI 選項組合 | NOT RUN | 上述具體覆蓋限制；圖片估價受初期 guard 影響，未補驗 |
| 批次 ZIP、所有合成／匯出變體 | NOT RUN | 已完成單片下載與畫布 JSON；其他變體未執行，含 H3 匯出也未算 PASS |
| LLM、H3、ComfyUI、T2I/I2I/T2V/I2V、AI 音訊 | DEFERRED_GENERATION | RTX 5090 有其他工作；本輪絕對禁止 |
| Previs、MCP 寫工具、實際 Dispatch／重試／GPU 壓力 | DEFERRED_GENERATION | 可能計算／生成／消費任務；全部未執行 |
| 真正生成後 QC／Canvas 自動回寫／租約釋放／failover／去重 | DEFERRED_GENERATION | 本輪沒有產生新影片；本報告不沿用歷史 PASS 冒充本輪結果 |

本次審計到此停止。產品程式碼未改、HEAD 未變、未 Commit／Push；等待使用者統一批准修復。已確認缺陷不能掩蓋未覆蓋範圍，因此最終選擇 **NON_GENERATION_UAT_INCOMPLETE**，不是 NON_GENERATION_UAT_PASS。
