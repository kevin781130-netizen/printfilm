# GENERATION_ORCHESTRATOR_SPEC｜K07 Generation Job 與派發路由規格（設計契約）

- 日期：2026-12-21｜切片：FILMPRINT-K07-B-API-PROVIDERS-AND-SPECS-R3（**本檔為設計規格；實作属后续切片**）
- **base 重錨**：`f348d78e913ad95e9a4c1956d6fb28ce50d4559e`（branch `k07/b-api-providers`）。
- **舊錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 與 `47f051a3` 不再作為本刀基準。
- **分層測試**：L1–L4＝純 CPU＋FakeTransport；**L5 真實 GPU 生成（RTX 5090）與付費 API 實連一律 `GATED NOT RUN`**（需用戶核准＋實機環境）。
- **歸屬一行**：K06＝本機 local_tts_asr＋字幕同步與混音；K07＝多 Provider TTS/ASR adapter 與路由（可包裝 local_tts_asr）；K07 不重做混音、時間軸時序或 K06 render queue。
- **既有可沿用模組（唯讀、未修改）**：`h3_context_ir`、`h3_comfy_executor`、`video_gate`（max_concurrency=1 單卡嚴格互斥）、`first_frame_generator`。
- **零新增第三方依賴**（純 stdlib）。**付費 API 須用戶核准**；adapter 硬門禁：`PAID_API_AUTHORIZATION_REQUIRED`／`TRANSPORT_NOT_CONFIGURED`／紅脫敏（redaction，見 MODEL_GATEWAY_SPEC.md）。

## 1. Generation Job 欄位（資料契約）

| 欄位 | 型別 | 說明 |
|---|---|---|
| job_id | str | 全域唯一（gateway 配發） |
| project_id / shot_id | str | 所屬專案／鏡頭 |
| provider | str | adapter id（api-llm／api-tts／api-asr／api-lip-sync／本機 comfyui／local_tts_asr…） |
| model / model_version | str | 模型與版本（缺→provider 預設或 "default"，如實） |
| input_assets | list | 輸入資產引用（audio/image/video 路徑或 id） |
| prompt / negative_prompt | str | 提示詞 |
| seed | int\|None | 确定性种子（None＝不指定） |
| parameters | dict | provider 特定参数（temperature/max_tokens/voice/language…） |
| status | enum | pending→queued→running→succeeded／failed／cancelled（＋retrying） |
| progress | float | 0.0–1.0（provider 上報或推估；如實標記来源） |
| retry_count | int | 已重試次数 |
| cost | float\|None | 成本（**只承載 upstream 回傳；缺→None，不編造**） |
| output_assets | list | 產出资产引用 |
| error | dict\|None | {code, message(redacted), retryable}——紅脫敏後落盤 |
| timestamps | dict | created_at／queued_at／started_at／finished_at（UTC ISO） |

## 2. 路由（派發管線）

1. **Priority Queue**：job 入列；priority＝使用者指定或 shot 順序；同級 FIFO。
2. **GPU Queue**：GPU 类 job（video/TTS/ASR 本機推理）進 GPU queue；**單卡嚴格互斥经 `video_gate`（max_concurrency=1）仲裁**——orchestrator 不繞過 gate 直接派發。
3. **VRAM Admission Control**：派發前核對 `estimated_vram_mb`（descriptor）與 currently-free VRAM（nvidia-smi 查詢属 L5 實機；L1–L4 以 FakeProbe）；不足→job 留在 queue（不搶佔、不 OOM）。
4. **Concurrency**：非 GPU provider（雲端 API）可並發；并发上限由 gateway 設定（默认保守值）；同一 job 不重复派發。
5. **Retry**：仅 `retryable=True` 之错误可重试；指数退避；retry_count 上限（预设 3，可调）；超限→failed（error 留存）。
6. **Fallback**：provider 群组内定义 fallback 顺序（如 api-tts → 本機 local_tts_asr）；fallback 须用户授权链完整（付費→本機降级无需付费核准，如實标记）。
7. **Timeout**：每 job  wall-clock timeout（预设按 provider 类）；超时→cancelled/failed（可重试则 retry）。
8. **Cancellation**：用户取消→排队中 job 直接 cancelled；running job 经 provider cancel 通道（video_gate slot 释放必执行——沿用 `video_gate.slot` finally 语义）。
9. **Cost Tracking**：每 job 承載 upstream cost（缺→None）；aggregate 按 project/shot 汇总；**不编造定价**；付费 provider 的 job creation 须带授权凭據（authorized 标记落盤）。

## 3. 与既有模块的对接（唯讀、未修改）
- `h3_comfy_executor`：ComfyUI 视频段派发（/prompt＋prompt_id；单卡互斥接力）——orchestrator 的 video job 经其执行，不重寫。
- `video_gate`：GPU 并发仲裁（max_concurrency=1）——VRAM Admission 之后、执行之前的硬闸。
- `h3_context_ir`：H3 context IR（视频段间上下文）——video job 参数组装沿用。
- `first_frame_generator`：首帧生成——i2i/i2v job 的前置资产。
- `local_tts_asr`（K06/K07-A）：本機 TTS/ASR——K07 可包裝为 provider（不重做混音／字幕時序）。

## 4. 未驗證（如實）
1. 本檔為**設計規格**——orchestrator 实作属后续切片；本切片仅交付契约＋adapter＋硬門禁。
2. L5 真实 GPU 生成（RTX 5090）与 VRAM 实测：`GATED NOT RUN`。
3. 付费 API 实连／真实 cost 回传：`GATED NOT RUN`；未发任何真实外网请求、未读取/印出任何真实 API key。
4. 真实并发/退避/fallback 行为：属实作切片的测试范围。