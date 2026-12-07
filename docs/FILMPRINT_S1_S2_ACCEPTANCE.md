# FILMPRINT — S1 + S2 驗收（Production State Layer + 自動 QC／Canvas 回寫）

- 分支：`universal-director-resume`（PR #1 → `universal-director`，未動 `main`、未合併、未 force-push）
- 範圍：僅後端；**未擴張前端**。下一階段為 S3（正式影片派發 + Project Owner 計費）。
- 最終狀態：見文末（`S1_S2_PASS` / `S1_S2_INCOMPLETE`）。

## 1. 交付內容

| 項目 | 檔案 | 說明 |
|---|---|---|
| S1 狀態層 | `backend/app/printfilm_studio/production_pipeline.py` | Shot 級 `video_task` 狀態 `pending/generating/completed/qc_failed/failed/cancelled/stale`；`mark_video_pending/generating/failed`；`record_video_output(strict=True)` 缺綁定即 fail-closed、須為已登記進行中任務、Previs SHA／分鏡修訂一致、QC 必須 PASS；同 Shot 同時僅一個進行中任務；相同 `task_id` 冪等；資產／Previs／分鏡修訂變更使進行中任務 `stale` 並拒收晚到輸出；無 Previs 不得派發 |
| S2 回寫薄層 | `backend/app/services/production_writeback.py`（新） | `reconcile_production_video_tasks(db, task_id=None)`、`notify_production_task_finished(task)`；沿用 TaskRuntime／TaskRun／ProductionPipeline／`evaluate_shot_qc`／Canvas Codec，**未新增** QC 引擎、排程器或 TaskRuntime |
| 通知掛點 | `backend/app/services/tasks/executor.py` | `_complete_task`／`_fail_task`／`_fail_task_before_start`／`_mark_cancelled` 於提交後呼叫 `_notify_production`（背景 Task、例外隔離，不阻塞收尾與 `settle_task` 計費） |
| 週期補償 | `backend/app/services/tasks/scheduler.py` | `_tick` 內（與既有 `reconcile_creation_sessions` 同層）呼叫 reconcile；無第二套 scheduler |
| CI | `.github/workflows/universal-director-validation.yml` | 加入 2 個新測試檔；`REQUIRE_E2E_INFRA=1` 使缺 ffmpeg／PG 時失敗而非 skip（`test_uni06_stage4_http_e2e.py` 同步） |

### Production Task Contract（S3 必須沿用）

- `TaskRun`：`domain="studio"`、`task_type="tool_video"`、`drama_project_id=<project_id>`。
- `payload["production"] = {project_id, shot_id, previs_sha256, storyboard_revision}`（`build_production_payload`）。
- 文件內任務識別 `shot.video_task.task_id == "task-<TaskRun.id>"`，派發前須先 `mark_video_pending`。
- 計費（S3 負責，本階段未改）：Billing Owner = Project Owner；Operator = 認證使用者；Admin 不為預設計費主體；無法確認 Project Owner 即拒絕派發。

## 2. 回寫流程與保證

1. 任務進入終態（succeeded／failed／cancelled）→ executor 掛點背景觸發，或 scheduler 週期掃描接手。
2. succeeded：解析結果 URL 為 static 根目錄內實體檔 → `record_video_output(strict=True)`（ffprobe、video stream、首幀解碼、SHA256、Previs SHA／檔案雜湊、分鏡修訂、既有 Shot QC）→ **PASS 才寫入**。FAIL → `qc_failed`（保留產物、持久化原因與 qc_report，不產生 video、不建立 video 節點）。產物缺失或位於 static 根外 → `qc_failed(ARTIFACT_MISSING)`。
3. 版本／任務已被取代（Previs、分鏡修訂、已非現行 `video_task`）→ 文件完全不動，僅標記 `rejected_stale`。
4. 寫入使用 `document_version` CAS（衝突重載重試，上限 3 次）；文件更新與 TaskRun 處理標記（`payload.production.writeback`）在**同一交易**提交，失敗整體回滾，並累計 `writeback_attempts`（上限 20 後標 `giveup`，不再重跑 ffprobe）。
5. 重啟／事件遺失／回寫中斷：狀態全部持久化於 DB（非記憶體），scheduler 掃描 `writeback IS NULL` 的終態任務接手；已處理任務回 `already_done`，零副作用。
6. 同任務雙 Worker：PG 以 `FOR UPDATE SKIP LOCKED` 讓後到者略過；SQLite 無行鎖，靠 CAS 保證單一寫入。

## 3. 15 項情境對照（SQLite 與真實 PostgreSQL 16 皆執行）

| # | 情境 | 測試 |
|---|---|---|
| 1 | 正常 PASS 回寫 | `test_pass_writes_canvas_video_node_and_marks_task` |
| 2 | QC FAIL 不回寫 | `test_qc_fail_keeps_artifact_and_never_fakes_completed`、`test_missing_or_escaping_artifact_is_qc_failed` |
| 3 | 同 task_id 事件重複 | `test_duplicate_task_event_is_idempotent` |
| 4 | 同 Shot 重複派發 | `test_duplicate_dispatch_unregistered_second_task_rejected`（S1：`test_pending_is_idempotent_and_single_active_task_per_shot`） |
| 5 | 舊 Previs SHA 拒收 | `test_old_previs_sha_rejected`（S1：`test_previs_change_marks_active_task_stale_and_rejects_late_output`） |
| 6 | 舊 storyboard revision 拒收 | `test_old_storyboard_revision_rejected` |
| 7 | 已完成但 DB 未寫入 | `test_completed_but_not_written_recovered_by_periodic_scan`、`test_scheduler_tick_performs_periodic_compensation` |
| 8 | 回寫中重啟 | `test_restart_mid_writeback_recovers_without_partial_state` |
| 9 | PG 交易失敗恢復 | `test_commit_failure_rolls_back_both_and_recovers` |
| 10 | 使用者取消 | `test_user_cancel_marks_cancelled_without_video` |
| 11 | Worker 異常退出 | `test_worker_abnormal_exit_failed_state_and_running_untouched` |
| 12 | 兩 Worker 搶同 Shot | `test_two_workers_racing_same_task_single_write`、`test_two_workers_racing_two_tasks_same_shot_only_registered_wins` |
| 13 | 產物存在但 DB pending | `test_artifact_exists_but_task_not_terminal_is_not_trusted` |
| 14 | 晚到舊任務不可覆蓋新版 | `test_late_old_task_cannot_overwrite_new_video`（S1：`test_late_old_task_cannot_overwrite_new_completed_video`） |
| 15 | 重複 reconcile 無副作用 | `test_repeated_reconcile_has_no_side_effects` |

另含：真實 executor 收尾掛點（`test_executor_finalizers_trigger_automatic_writeback`）、通知失敗不影響收尾（`test_notify_hook_writes_back_and_never_raises`）。環境 fixture 斷言 `engine.dialect.name`，確保「postgres」參數實際跑在 PostgreSQL。

## 4. 測試結果

- 新增測試：`test_uni07_stage4_state.py` 13 個、`test_uni07_stage4_writeback.py` 20 個函式 × 2 後端 = 40 個案例；合計 33 個函式／53 個案例，**53 passed**（`REQUIRE_E2E_INFRA=1`、ffmpeg／ffprobe 實際存在、PostgreSQL 16 於 127.0.0.1:5432）。
- CI 清單 34 個後端測試檔（含 UNI-04/05/06 與新增 UNI-07、`test_video_task_lifecycle_gpu_lease`、`test_task_runtime_watchdog`、`test_gpu_lease`）：**384 passed, 2 skipped, 0 failed**。
- 2 個 skip 皆為既有且有正當理由：`test_gpu_lease.py:322`（Windows kernel32 語意，Linux 不適用）、`test_live_local_agent_acceptance.py:46`（需操作者啟用的實機 LM Studio）。本次**沒有新增** skip；新測試缺 ffmpeg／PG 時於 CI 直接失敗。
- 輸出紀錄：本機暫存 `s1s2_final.txt`、`s1s2_uni07.txt`、`s1s2_targeted.txt`（工作階段 scratchpad，非倉庫檔案）；CI 結果以 PR #1 最新 run 為準。
- 未執行兩小時全量；前端／Admin 未改動，未重跑。

## 5. 證據摘要

- **自動 QC**：`probe.frame_decoded is True`、64 字元 SHA256、`qc_status == "PASS"` 才寫入；損毀影片 → `qc_failed` 且 `qc_report.passed is False`、產物仍在、無 video／節點；缺檔／越界路徑 → `ARTIFACT_MISSING`。
- **自動 Canvas 回寫**：`video:<shot>` 節點 `status=completed`、`qcStatus=PASS`；`document_version` 恰好 +1；TaskRun `writeback="written"`；`resume_production.qc_passed_shots` 含該 Shot。
- **重啟恢復**：計算途中 `CancelledError` 後文件版本不變、標記為空；「重啟」後由無參數掃描完成；commit 失敗時文件與標記同回滾，`writeback_attempts==1`，下一輪補償成功。

## 6. 已知邊界與剩餘阻塞（不得宣稱整體工程完成）

1. **S3 未做**：目前無正式入口建立帶 `payload.production` 的 `studio/tool_video` TaskRun；自動回寫僅對符合契約的任務生效，且測試以符合契約的 TaskRun 夾具 + 真實 executor 收尾函式驗證，**未經真實影片生成端到端驗證**。
2. 由 poller 收尾的 `awaiting_poll` 任務不經 executor 掛點，依賴 scheduler 週期補償（延遲 ≤ 一個 tick），而非即時通知。
3. 結果 URL 為遠端（OSS）且無本機檔時 fail-closed 為 `qc_failed(ARTIFACT_MISSING)`——系統設計為「先落本地」，此為刻意保守。
4. MCP `production_record_video` 手動路徑未改為 strict（維持相容）。
5. `giveup`（連續 20 次例外）需人工處理，尚無管理端入口。
6. 前端 G9（含 `task-` 前綴的 taskId 節點被 `/tasks/query` 輪詢覆蓋）未處理，依指示不擴張前端。
7. 實機項目（RTX 5090 真實影片生成、VRAM 交接、真實重啟恢復、macOS 遠端控制等）仍為 `EXTERNAL_BLOCKED / NOT_RUN`。

## 7. 最終狀態

`S1_S2_PASS`（S1/S2 範圍內工程驗收通過；整體 Universal Director 仍待 S3 與實機驗收）
