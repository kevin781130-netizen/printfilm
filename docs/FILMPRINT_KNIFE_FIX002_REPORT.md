# KNIFE FIX-002 — 有效運算來源與模型目錄

日期：2026-12-11。結論：**FIX002_PASS（非生成）**。
基準：`feat/model-library-bootstrap-20261207` / `d4a957fa4b7ac8c3f3528706b631deb6278bb889`。

## 根因、權威與邊界

原 Engine 運算來源切換只改預設模型，前台目錄仍加入全量預設，派發亦可能接受其他來源。
Studio 文字選單另將設定中的靜態 ID 當成可用模型，還有選第一個模型／硬編碼雲端模型的退路。

本輪新增 `backend/app/services/effective_compute.py` 薄政策層：讀取既有 RoutingSnapshot、
EngineComputeSelectionRow 與 Provider 綁定，不建立第二套 Registry、TaskRun 或資料庫。
圖片／影片來源各自以既有管理端持久化選擇為準；**不是全平台單一開關**。
文字沿用既有有效預設模型的優先 Provider 綁定；未設定時拒絕使用隱含來源。
沒有新增全平台文字來源開關，也沒有修改使用者現有來源或 Provider 設定。

共用核心只保留整合點：model_settings 載入來源、logical_model_router 過濾候選、
media runtime 封住 legacy／固定路由繞過、目錄與 agent/config 呼叫政策層。
這些入口必須接到同一政策才能阻止舊 ID 或直接 API 請求繞過前端；不能只靠前端 Adapter。

## 行為與相容性

- 目錄與派發共用來源限制；本機離線／不存在不換雲端，跨來源固定路由亦拒絕。
- 保留既有邏輯模型 ID、API 路徑及 body；新增來源、Provider、錯誤等回應欄位。
- `dummy`、`placeholder`、`your-api-key` 不算有效憑證；雲端無路由則目錄為空並回報原因。
- `/api/media-models` 與 `/api/printfilm-studio/agent/config` 支援選用的 `refresh=true`。
- 本機文字 Provider 只執行 loopback `/v1/models` GET；不接受重新導向，不呼叫推論／載入端點。
- 模型清單在既有快照上形成記憶體投影：30 秒查詢快取、60 秒到期拒絕使用。
  這是探查快取，不是第二套 Model Registry；不回寫 DB，不自動啟用已停用的模型。
- 清單動態加入實際模型，排除 embedding；已不存在的上游 ID 無法派發。
- 原 `lmstudio-local:qwen9b` 是既有設定中的邏輯別名，本輪保留其 ID 相容性。
  UI 現在顯示真實 upstream ID：`deepseek-v4-pro-qwen3.5-9b-uncensored-heretic.gguf`，
  不將此別名當成硬編碼模型清單。切換／移除模型的邊界以替身 GET 清單驗證。
- Studio、漫劇及短影片沿用同一媒體目錄；文字節點／預設面板使用同一 agent/config。
  已失效選擇顯示錯誤；移除硬編碼的雲端預設退路，明確生成前仍由後端校驗。

## 修改檔案

- 新增：`backend/app/services/effective_compute.py`、`backend/tests/test_effective_compute.py`。
- Backend 整合：`services/model_settings.py`、`logical_model_router.py`、`model_routing_config.py`、
  `llm_client.py`、`media_catalog.py`、`media_models/runtime.py`、`engines/service.py`、
  `api/projects.py`、`printfilm_studio/agent/routes.py`。
- Frontend：`api.ts`、`hooks/useMediaModelsCatalog.ts`、Studio 的 `api.ts`、`WorkspacePanels.tsx`、
  `StudioModelSelect.tsx`、`modelPreferences.ts`、`agent/BatchRunDialog.tsx`、
  `canvas/InlineTextComposer.tsx`、`canvas/TextGenerationEditor.tsx`。
- Admin：`pages/engines/ModelManagementPage.tsx` 的來源契約說明。
- 調整既有測試：`frontend/tests/printfilmStudioWritingContext.test.mjs` 不再期待隱含雲端模型。

## 安全與合約測試

| 要求 | 結果 |
|---|---|
| 本機／雲端各自限制 Provider | PASS：候選路由、目錄及 pin_route 拒絕跨來源 |
| 本機模型消失／離線 | PASS：MockTransport 清單替換、503、過期探查均拒絕；沒有雲端請求 |
| 無憑證／dummy | PASS：目錄不可用、LLM 前置拒絕；沒有用 dummy 冒充可用 |
| 前後端清單一致 | PASS：實機頁面取得來源與 Provider 標籤，對照 /media-models 回應 |
| LM Studio 動態清單 | PASS：實際 GET 成功取得七個非 embedding 模型；替身驗證模型更換 |
| 不存在的 ID／沒有文字預設 | PASS：明確拒絕，不偷偷挑第一個雲端模型 |
| 沒有第二套 Registry | PASS：原快照／DB 不變，探查只形成記憶體投影 |
| 舊 API／選擇相容 | PASS：既有 Provider、通用文字、Seedance 路由及前端選擇測試通過 |

最終 Backend 統一回歸 **99 passed**，Frontend **33 passed**；型別與 Build 通過。
實機目前圖片來源 cloud，沒有有效雲端模型可列出，正確顯示不可用；影片來源 local，
目錄僅列 local-video Provider；文字來源 local，顯示 LM Studio 真實模型清單。
未在實機改動來源／Provider；切換組合由隔離合約測試覆蓋。

`/v1/models` 成功僅代表模型探索成功，不代表權重已載入、可推論或 GPU 可用。
雲端憑證是否被上游接受、真實生成與本機載入均為 **DEFERRED_GENERATION**。

本機證據：`.work/real-machine/final-two-knives/` 的 backend-final.log、frontend-final.log、
browser-results.json、model-defaults.png。檔案不含於提交；密碼／Token 未寫入報告。
