# PRINTFILM 本地客製化與上游同步政策

盤點日期：2026-12-11。工作分支 `feat/model-library-bootstrap-20261207`，基準
`d4a957fa4b7ac8c3f3528706b631deb6278bb889`。

## 來源與證據限制

目前只有 origin：`https://github.com/kevin781130-netizen/printfilm.git`。本機分支為
`feat/model-library-bootstrap-20261207` 與 `universal-director-resume`；目前沒有已確認的
upstream remote 或 upstream-mirror 分支。**真正上游 Repository URL、授權及上游基準 SHA 待確認**，
不得把 origin 或歷史初始提交逕自視為原始上游。本輪未新增 remote、連線查找上游、切換或建立分支。

下表的「共用核心」是按職責及本機歷史判定的整合面，不代表已與真正上游逐檔比對。
本地歷史已有早期漫劇功能及後續 Studio、私有媒體、模型／引擎整合；缺少上游基準時，
無法精確宣稱每一行是上游原碼或本地新增。正式同步前須建立三方基準，不能只按目錄覆蓋。

## 功能邊界與高耦合清單

| 檔案／目錄 | 目前職責與邊界 | 同步衝突風險／建議隔離位置 |
|---|---|---|
| frontend/src/pages/drama/OutlineStep.tsx | 共用漫劇頁面；掛載時混有摘要、資產及分集補派邏輯 | 高：生命週期和命令耦合。FIX-001 僅移除掛載派發，以 features/drama-settings/service.ts 封裝既有 API；按鈕呼叫既有任務命令 |
| frontend/src/api/drama.ts；backend/app/api/drama/scripts.py、agents.py | 共用 HTTP 合約：GET/PATCH 資料與 POST 生成端點分離 | 高：維持路徑、body、response、權限與租約語義；不得讓 GET/PATCH 隱含生成 |
| backend/app/services/drama/jobs.py、agents.py、llm.py | 既有摘要及後續任務編排；生成明確經 TaskRun 與 llm_client | 高：保留既有顯式生成流程；客製策略經服務入口，禁止另建任務系統 |
| backend/app/services/llm_client.py、logical_model_router.py、model_settings.py | 共用入口已接本地／雲端邏輯模型路由和 Provider 協定 | 高：本地整合已直接接入共用呼叫面；未來保留薄入口並以 provider_adapters 擴展，不複製 Registry |
| backend/app/services/provider_adapters.py、openai_text_provider.py、localai_image_provider.py、local_video_provider.py、comfyui/provider.py | 已有受信任 Provider Adapter 邊界與 capability exact-match | 中：沿用既有註冊、連線、提交、交付合約；模型包資料不能註冊任意程式 |
| backend/app/services/engines/* | 獨立 contract、adapter、registry、controller client、manifest | 中：沿用既有 Engine Registry；本地 runtime 差異在 adapters/runtimes，不散入漫劇頁面 |
| backend/app/services/tasks/*、models_tasks.py | 單一 TaskRun、直接文字執行與媒體調度 | 高：不建立第二套任務／計費／重試系統；同步需驗證去重、提交後執行、取消、權限 |
| frontend/src/features/printfilm-studio/*；backend/app/printfilm_studio/integration/* | Studio 功能相對集中；integration 已包裝核心服務 | 中：優先延伸既有 integration，保留核心資料模型及存取控制 |
| backend/app/services/production_writeback.py、engine_hooks.py | 生產派發與既有畫布／任務回寫整合 | 高：跨核心資料與事件，需回寫及持久化相容性測試 |
| frontend/src/lib/mediaUrl.ts、mediaSession.ts；frontend/vite.config.ts；Backend 私有媒體授權層 | 跨前端、Cookie、Proxy 與授權的整合面 | 高：FIX-006 工作樹修改須原樣保留；同步不得覆蓋私有媒體隔離或公開掛載素材 |

FIX-001 的本地 Service 是既有 dramaApi 的薄 Adapter，不建立第二套 Provider、Model、Engine、
TaskRun 或資料庫。React 頁面僅連接讀取結果／按鈕事件；路由和推論保留在既有 Backend。
必須修改 OutlineStep 的原因：隱含派發的擁有者正是該頁的 useEffect，單新增 Adapter 無法取消
原有生命週期副作用。因此只更換該整合點，沒有重構其他模組或改 API。

## 未來 Git 同步策略（本輪僅文件，不執行）

1. 使用者確認真正上游 URL、授權與共同基準；記錄 upstream SHA 與本地客製化清單。
2. `upstream-mirror` 僅追蹤原始上游，不放本地功能；更新前保存可追溯基準。
3. `integration/upstream-sync` 選擇性整合上游提交並處理上述契約衝突；先審查相依與 migration。
4. 完成合約、權限、持久化及非生成驗收後，由使用者批准整合至本地產品分支。
5. 禁止以整個目錄覆蓋、強制推送或自動解衝突方式更新本地產品分支。

**Adapter 目錄本身不會阻止 Git 覆蓋。** 保護取決於隔離、合約測試、三方審查及整合 Gate；
本輪沒有聲稱已安裝自動保護機制。未確認上游以前，不啟用自動同步。

## 相容性驗收要求

- FIX-001：真實掛載／刷新／設定開啟無生成 POST；讀取及手動保存不接觸 LLM；
  失敗狀態不隱藏已存 Summary；明確按鈕只送一次既有摘要命令；錯誤不新增雲端 fallback。
- Adapter Contract Tests：以既有 dramaApi 型別約束 port，驗證既有 HTTP 路徑、方法、body、
  response 和失敗傳遞；Provider 使用既有受信任協定，測試以替身 transport 執行。
- 私有媒體：5173 的 PNG/MP4/MP3 MIME、Cookie、Range、Owner/Anonymous/未授權隔離不得回歸。
- 任務／模型／引擎：既有去重、取消、派發、計費、scope、GPU Lease、回寫合約必須保留；
  本輪未執行生成或 GPU 驗收，未來實際生成另需使用者授權與資源 Gate。
- 正式同步時執行對應 TypeScript、Build、非生成前後端／Adapter 測試；保存差異、未測範圍與證據。
