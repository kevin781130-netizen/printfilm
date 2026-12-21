# MODEL_GATEWAY_SPEC｜K07 Model Gateway：Provider 契約、硬門禁與路由規格

- 日期：2026-12-21｜切片：FILMPRINT-K07-B-API-PROVIDERS-AND-SPECS-R3｜實作：`backend/app/services/model_gateway/api_providers.py`（本切片）
- **base 重錨**：`f348d78e913ad95e9a4c1956d6fb28ce50d4559e`（branch `k07/b-api-providers`）。
- **舊錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 與 `47f051a3` 不再作為本刀基準。
- **分層測試**：L1–L4＝純 CPU＋FakeTransport（本切片已實跑全綠）；**L5 真實 GPU 生成（RTX 5090）與付費 API 實連一律 `GATED NOT RUN`**（需用戶核准＋實機環境）。
- **歸屬一行**：K06＝本機 local_tts_asr＋字幕同步與混音；K07＝多 Provider TTS/ASR adapter 與路由（可包裝 local_tts_asr）；K07 不重做混音、時間軸時序或 K06 render queue。
- **既有可沿用模組（唯讀、未修改）**：`h3_context_ir`、`h3_comfy_executor`、`video_gate`（max_concurrency=1 單卡嚴格互斥）、`first_frame_generator`。
- **零新增第三方依賴**（純 stdlib）。**付費 API 須用戶核准**；adapter 硬門禁：`PAID_API_AUTHORIZATION_REQUIRED`／`TRANSPORT_NOT_CONFIGURED`／紅脫敏（redaction）。

## 1. 範圍與非範圍

- **範圍（本切片）**：雲端 API provider adapters（LLM／TTS／ASR／LipSync）＋紅脫敏＋付費 API 硬門禁＋transport protocol；`ApiProvider` 基類與 `descriptor()` 契約。
- **非範圍**：混音／字幕時序／render queue（K06 職責）；orchestrator 派發（見 GENERATION_ORCHESTRATOR_SPEC.md，属后续切片）；本機 provider（K07-A `local_providers` 切片，另錨）。

## 2. 介面（api_providers.py，工單指定、不得偏離）

### 2.1 常數與紅脫敏
- `SENSITIVE_KEYS = ("api_key", "authorization", "bearer")`；`REDACTED = "[REDACTED]"`。
- `redact_secrets(value, secrets)`：遞迴——dict 敏感 key 值改 REDACTED；str 把 secrets 子字串改 REDACTED；list 逐項遞迴；其餘原樣。

### 2.2 ApiProviderError
- `ApiProviderError(code, message=None)`：`self.code = code`；`super().__init__(message if message is not None else code)`。穩定錯誤碼彙總：`PAID_API_AUTHORIZATION_REQUIRED`、`TRANSPORT_NOT_CONFIGURED`、`CAPABILITY_NOT_SUPPORTED`、`MISSING_REQUEST_FIELD`、`UPSTREAM_ERROR`。

### 2.3 ApiProvider 基類
- 屬性：`id, kind, capabilities, endpoint, request_fields, required_fields`。
- `__init__(api_key, model=None)`：api_key 必須非空字串，否則 `ValueError`。
- `descriptor()` → `{"id", "kind", "model", "requires_paid_authorization": True, "capabilities": list(...)}`。
- `invoke(request, *, authorized=False, transport=None)` **判定順序（fail-closed）**：
  1. `not authorized` → `PAID_API_AUTHORIZATION_REQUIRED`（付費 API 須用戶核准）；
  2. `transport is None` → `TRANSPORT_NOT_CONFIGURED`（**絕不實連**）；
  3. `_check_capability(request)`：request 含 "capability" 且不在 capabilities → `CAPABILITY_NOT_SUPPORTED`；
  4. 缺 required_fields → `MISSING_REQUEST_FIELD`；
  5. body 映射（request key → body key；缺 "model" 補 `self.model or "default"`）；headers 含 `Authorization: Bearer <api_key>`；`transport.post(url=endpoint, headers=…, body=…)` → `(status, payload)`；
  6. status 非 2xx → `UPSTREAM_ERROR`（**訊息已 redact**）；
  7. `_finalize(payload)`：先 `redact_secrets(payload, (self.api_key,))`；dict 且無 cost 欄位（"cost"/"total_cost"/"total_cost_usd"/"cost_usd" 皆缺）→ 設 `cost=None`（**不編造定價**）。

### 2.4 四 adapter（id／kind／endpoint／request_fields／required_fields）
| adapter | id | kind | capabilities | endpoint | required |
|---|---|---|---|---|---|
| ApiLlmAdapter | api-llm | llm | text_generation | /v1/llm | prompt |
| ApiTtsAdapter | api-tts | tts | text_to_speech | /v1/tts | text |
| ApiAsrAdapter | api-asr | asr | speech_to_text | /v1/asr | audio |
| ApiLipSyncAdapter | api-lip-sync | lip_sync | lip_sync | /v1/lip-sync | audio, text |

（request_fields 全表見原始碼；LLM 含 prompt/model/max_tokens/temperature/system。）

## 3. Transport protocol
- `transport.post(url, headers, body) -> (status, payload)`——**注入式**；生产綁定真實 HTTP client 属后续切片（須用戶核准付費 API）；L1–L4 測試以 FakeTransport（記錄 calls、回 responder 之 (status, payload)）。

## 4. 路由與 gateway（設計契約）
- registry 以 `descriptor()` 註冊；`requires_paid_authorization=True` 之 provider 僅在呼叫端显式 `authorized=True` 時可派發。
- 本機 GPU 派發（video 生成）不經本檔——走 `h3_comfy_executor`＋`video_gate`（max_concurrency=1）；本機 TTS/ASR 走 K07-A `local_tts_asr` 包裝（可包裝、不重做混音）。
- 成本追蹤：`_finalize` 只承載 upstream 回傳之 cost 欄位；缺欄位→None（不編造）。

## 5. 未驗證（如實）
1. L5 真實 GPU 生成（RTX 5090）：`GATED NOT RUN`。
2. 付費 API 實連（任何真實 endpoint／金鑰）：`GATED NOT RUN`；本切片未發任何真實外網請求、未讀取/印出任何真實 API key。
3. 真实 HTTP transport 绑定与重试／fallback：属 orchestrator 后续切片。