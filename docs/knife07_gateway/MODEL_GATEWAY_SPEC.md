# MODEL_GATEWAY_SPEC｜K07 Model Gateway：Provider 契約、硬閘門與路由規格

- 日期：2026-12-21｜切片：FILMPRINT-K07-FIX-AND-SLIM（**本檔與實作 100% 對齊**；前版所述 `ApiProvider` 平行架構已刪除）。
- **base 錨**：`f348d78e913ad95e9a4c1956d6fb28ce50d4559e`；**整合錨**：`9786286bd388362f3e088336b5c68e0ca276b4a3`（K07-D 交付）。
- **分層測試**：L1–L4＝純 CPU＋FakeTransport（已實跑全綠）；**L5 真實 GPU 生成（RTX 5090）與付費 API 實連一律 `GATED NOT RUN`**（需用戶核准＋實機環境）。
- **歸屬一行**：K06＝本機 local_tts_asr＋字幕同步與混音；K07＝多 Provider adapter 與路由；K07 不重做混音、時間軸時序或 K06 render queue。
- **零新增第三方依賴**（純 stdlib）。**付費 API 需用戶核准**；硬閘門：`PAID_API_AUTHORIZATION_REQUIRED`／`TRANSPORT_NOT_CONFIGURED`／紅脫敏（redaction）。

## 1. 範圍與非範圍

- **範圍**：Provider 契約（base.py）＋本機 adapter（local_providers.py）＋雲端 API adapter（api_providers.py）＋ProviderRegistry 路由＋紅脫敏。
- **非範圍**：混音／字幕時序／render queue（K06 職責）；orchestrator 派發語意（見 GENERATION_ORCHESTRATOR_SPEC.md——**已實作**，非「後續切片」）。

## 2. 單一架構（K07-FIX-SLIM：第二套平行架構已刪）

- 雲端 adapter（ApiLlm／ApiTts／ApiAsr／ApiLipSync）**直接繼承 `BaseProviderAdapter`**，沿用 `ModelDescriptor`／`CapabilityType`／`ProviderError`，以 `registry.register()` 註冊進**同一個** `ProviderRegistry`。
- **已刪除**：`ApiProviderError` 類別、`descriptor()` dict 契約、`invoke()` 雙軌、executor 的 `api_adapters` 參數與專屬映射。能力詞彙統一為 `CapabilityType`（`llm`／`tts`／`asr`／`lip_sync`——不再有 `text_generation` 等自有詞表）。

## 3. 紅脫敏（base.py；B6 強化）

- `SENSITIVE_KEYS = ("api_key", "authorization", "bearer")`；`REDACTED = "[REDACTED]"`。
- `redact_secrets(value, secrets)`：遞迴——dict 敏感 key（**比對不分大小寫**：`Authorization`／`API_KEY`／`Bearer`…）值改 REDACTED，其餘 key 亦遞迴；str 把 secrets 子字串與 **`sk-` 前綴 token（`sk-[A-Za-z0-9_-]{8,}`）** 改 REDACTED；list／tuple／set／frozenset／bytes 逐項遞迴；其餘原樣。
- **transport 例外訊息先紅脫敏再包 ProviderError**（`API_TRANSPORT_ERROR`／`LMSTUDIO_TRANSPORT_ERROR`／`COMFYUI_TRANSPORT_ERROR` 等）；upstream 錯誤（`UPSTREAM_ERROR`）與回應 payload 皆經脫敏；不編造定價（cost 缺→None）。

## 4. ProviderRegistry 路由（閘門順序，fail-closed）

`dispatch(request)` 判定順序：
1. **FeatureFlags**：能力关闭 → `FEATURE_DISABLED`（retryable=False）。
2. **resolve**：model＋provider → `MODEL_NOT_FOUND`／`MODEL_AMBIGUOUS`。
3. **supports**：adapter 不支援該能力 → `CAPABILITY_UNSUPPORTED`。
4. **付費授權統一閘門（B3）**：`descriptor.requires_paid_authorization=True` 且 provider 未經 `registry.authorize(...)`（或建構子 `authorized_providers`）→ `PAID_API_AUTHORIZATION_REQUIRED`（retryable=False）。**任何路徑都套用**（本機＋雲端同一道）。
5. `adapter.execute(request)`：transport 未注入 → `TRANSPORT_NOT_CONFIGURED`；缺必填 → `MISSING_REQUEST_FIELD`；**成功卻無有效產出 → `EMPTY_OUTPUT`**（retryable=False，B2）。

## 5. 雲端 adapter（api_providers.py）

- 建構子：`ApiProviderAdapter(*, api_key, transport=None, model="", model_version="")`——api_key 非空字串否則 ValueError；`model` 為註冊模型名（預設 `"default"`；job.model 須相符方可 resolve）。
- `descriptors()` → `ModelDescriptor(provider=name, model=model or "default", capabilities=(capability,), requires_paid_authorization=True, pricing_known=False)`。
- transport protocol（注入式）：`transport.post(url, headers, body) -> (status, payload)`；headers 含 `Authorization: Bearer <api_key>`；body 依 `request_fields` 映射（缺 model 補 `model or "default"`）。非 2xx → `UPSTREAM_ERROR`（訊息已 redact）。

| adapter | name | kind | capability（CapabilityType） | endpoint | required | 產出（output_assets） |
|---|---|---|---|---|---|---|
| ApiLlmAdapter | api-llm | llm | LLM | /v1/llm | prompt | `text`/`content` → `[{"kind":"text","text":…}]` |
| ApiTtsAdapter | api-tts | tts | TTS | /v1/tts | text | `audio` → `[{"kind":"audio","path":…}]` |
| ApiAsrAdapter | api-asr | asr | ASR | /v1/asr | audio | `cues`/`segments` → `[{"kind":"cues","cues":…}]` |
| ApiLipSyncAdapter | api-lip-sync | lip_sync | LIP_SYNC | /v1/lip-sync | audio, text | `video`/`output` → `[{"kind":"video","path":…}]` |

## 6. 本機 adapter（local_providers.py；B2 語意）

- **LMStudioAdapter**（LLM）：OpenAI chat 格式 `messages`（未帶時由 `prompt` 構成 `[{"role":"user","content":prompt}]`，空→`EMPTY_PROMPT`）；解析 `choices[0].message.content`——空字串或缺少→`EMPTY_RESPONSE`（fail-closed）；產出 `[{"kind":"text","text":…}]`。互通欄位：`http://127.0.0.1:1234/v1/chat/completions`（記錄用，**絕不實連**）。
- **ComfyUIAdapter**（T2I/I2I/T2V/I2V，requires_gpu=True）：`{}`／空回應→`EMPTY_RESPONSE`；**只回 `prompt_id`（已送出）而無最終產出資產→`INCOMPLETE_OUTPUT`**（不得標 succeeded）；有 `output_assets`/`assets` 才成功。互通欄位：`http://127.0.0.1:8188/prompt`、`client_id` 前綴 `k07-comfy-`、gate 名 `video_gate`（生产 GPU 派發仍由 h3_comfy_executor 執行，K07 不重寫 executor）。
- **LocalTtsAsrAdapter**（TTS/ASR 薄層）：handler 注入制；TTS 產出 `[{"kind":"audio","path":…}]`、ASR 產出 `[{"kind":"cues","cues":…}]`；K07 不重做混音／字幕時序。

## 7. 未驗證（如實）

1. L5 真實 GPU 生成（RTX 5090）：`GATED NOT RUN`。
2. 付費 API 實連（任何真實 endpoint／金鑰）：`GATED NOT RUN`；本切片未發任何真實外網請求、未讀取／印出任何真實 API key。
3. 真實 HTTP transport 綁定與重試／fallback：屬 production wiring 后续切片。