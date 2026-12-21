# GENERATION_ORCHESTRATOR_SPEC｜K07 Generation Job 與派發路由規格（**與實作對齊版**）

- 日期：2026-12-21｜切片：FILMPRINT-K07-FIX-AND-SLIM。
- **實作狀態（誠實更新）**：orchestrator **已實作**（K07-C `70c05c3`→K07-D `9786286`→本次 FIX-SLIM），非「僅設計規格」；`build_gateway_executor` 已實作並匯出。
- **base 錨**：`f348d78e913ad95e9a4c1956d6fb28ce50d4559e`；**整合錨**：`9786286`。
- **分層測試**：L1–L4＝純 CPU＋Fake/FakeTransport（已實跑全綠）；**L5 真實 GPU（RTX 5090）與付費 API 實連一律 `GATED NOT RUN`**。
- **零新增第三方依賴**（純 stdlib）。

## 1. Generation Job 欄位（job_model.py——**實作現況**）

`GenerationJob` 完整 **18 欄位**：`job_id, project_id, shot_id, provider, model, model_version, input_assets, prompt, negative_prompt, seed, parameters, status, progress, retry_count, cost, output_assets, error, timestamps`。

- `status`：**實際列舉** `JobStatus`＝`queued／running／succeeded／failed／cancelled／timed_out`（**無 pending、無 retrying**——retry 以 `running→queued` requeue＋`retry_count` 遞增表達；前版規格所列 pending／retrying 不存在，如實更正）。
- 嚴格狀態機：`queued→running／cancelled`；`running→四終態／queued（retry requeue）`；**終態不可逆**（ValueError）。
- `progress ∈ [0,1]`（`set_progress` 严格验证；**retry requeue 時歸零**——O2）。
- `cost`：缺資料預設 `None`（**只承載 upstream 回傳；不編造**）。
- `error`：`{code, message(redacted), retryable}`。
- `timestamps`：`started_at／updated_at／finished_at`（UTC ISO；**無 created_at／queued_at 獨立欄位**——如實更正）。

## 2. 路由（orchestrator.py——**實作現況**）

1. **Priority Queue**：`enqueue(job, priority)`；高優先先出、同優先 FIFO；cancelled 条目 lazy-skip。
2. **GPU 單併發互斥**：`max_gpu_concurrency`（預設 1）；已滿→`begin_next()` 回 None。**與 video_gate 的關係（如實）**：本 orchestrator **不取得 video_gate slot**——目前靠 `max_gpu_concurrency=1` 內部互斥；與 K06／H3 其他 GPU 工作的跨系統互斥属 production wiring 后续切片（未實作，如實揭露）。
3. **VRAM Admission Control**：入列時 `estimated_vram_mb > vram_limit_mb`（預設 32768 MiB，**estimated／UNVERIFIED**）→ `VRAM_EXCEEDED` fail-closed 不入列。**估值來源＝呼叫端傳入值**（非 descriptor 自動查詢；nvidia-smi 查詢属 L5 實機，GATED）。**Fallback clone 帶原 job 估值照樣過准入**（B5）。
4. **Concurrency**：GPU 路徑單併發；雲端 API 並發上限属 production wiring 后续（未實作，如實）。
5. **Retry**：僅 `retryable=True` 可 retry；`max_retries`（預設 3）；**指數退避未實作**（如實——requeue 立即重排）；超限→FAILED（error 留存）。
6. **Fallback（B5 限深＋K07-FINAL-2FIX 跨 provider 目標 model）**：`fallback_map`（dict，**優先**）支援 `provider_name`（沿用原 model）**或 `(provider_name, target_model)` tuple**——clone 時套用目標 `provider` 與 `model`（例如 `{"api-tts": ("local_tts_asr", "local-tts-asr")}`——目標 model 須與已註冊 adapter 的 descriptor model 相符，讓付費降級到本機真正打通）；`fallback_provider` 回呼（向後相容）回傳同形（str 或 (provider, model) tuple）。**`max_fallback_depth`（預設 3）**——depth≥上限不再 clone（防環狀無限串接）；clone job_id＝`<orig>-fb` 鏈式、帶原 parameters／VRAM 估值。付費→本機降級之授權鏈如實標記（本機 provider 免費，無需付費核准）。
7. **Timeout（B4）**：`begin_next(timeout_sec)` 掃描 running 超時→TIMED_OUT（释放 slot）；**`process_next(timeout_sec)` 於 executor 返回後依注入 `clock` 檢查 `elapsed > timeout_sec`→TIMED_OUT**（補同步執行期間掃描不到的空窗；**不可標 succeeded**）。
8. **Cancellation（B4）**：queued→直接 CANCELLED（不計 unknown_cost——O1）；**執行中 `cancel(job_id)` 安全標 CANCELLED＋释放 slot＋不擲例外**；`complete()` 對已達終態之 job **不覆蓋**（executor 結果安全丢弃）。
9. **Cost Tracking**：`known_cost_total`＋`unknown_cost_job_count`（**已執行且 cost 缺失才計 unknown**；queued 取消不計）；不編造定價。

## 3. build_gateway_executor（orchestrator.py；**单一 registry 路徑**）

`build_gateway_executor(registry)` → `executor(job) -> result dict`（供 `orchestrator.complete`）：
- adapter 解析：`registry.get_adapter(job.provider)`；無→`ProviderError("MODEL_NOT_FOUND")`。**api_adapters 双轨与其专属映射已删除**（云端 adapter 直接注册同一 registry）。
- capability 推導：優先用 `job.parameters["capability"]`（`CapabilityType.coerce`）；否則 descriptors 找 `model == job.model`，恰 1 能力取之；0／>1→`CAPABILITY_AMBIGUOUS`／`MODEL_NOT_FOUND`。
- `registry.dispatch(...)` 統一強制：FeatureFlags→FEATURE_DISABLED、resolve、supports、**付費授權→PAID_API_AUTHORIZATION_REQUIRED**（B3）。
- **B1 output_assets 強制**：回應 `dict(GatewayResponse.result)` 須含非空 `output_assets`（文字／音檔路徑／字幕 cues／ComfyUI 產物），否則 fail-closed `EMPTY_OUTPUT`——**成功状态卻無有效产出不得標 succeeded**；`job.output_assets` 由 `complete()` 写入（整合測試断言實際內容）。cost 缺省 None。
- 錯誤映射：`ProviderError`→failed dict（retryable=True 才走 retry／fallback）；其他例外→`EXECUTOR_EXCEPTION`（retryable=True）；**所有訊息寫入 job.error 前經紅脫敏**（B6）。

## 4. 與既有模組的對接（唯讀、未修改）

- `h3_comfy_executor`：ComfyUI 視頻段派發（/prompt＋prompt_id）——orchestrator 的 video job 經其執行，不重寫。
- `video_gate`：GPU 并发仲裁（max_concurrency=1）——見 §2.2 如實揭露（目前未接線）。
- `local_tts_asr`（K06/K07-A）：本機 TTS/ASR——K07 以薄層 adapter 包装（不重做混音／字幕時序）。

## 5. 未驗證（如實）

1. L5 真實 GPU 生成（RTX 5090）與 VRAM 實測：`GATED NOT RUN`。
2. 付費 API 實連／真實 cost 回傳：`GATED NOT RUN`；未發任何真實外網請求、未讀取／印出任何真實 API key。
3. video_gate 跨系統互斥、雲端並發上限、指數退避、排程器／production wiring：未實作（属后续切片）。
4. 变异測試未跑。