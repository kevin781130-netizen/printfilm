# FILMPRINT Universal Director — 最終收斂驗收

## 最終狀態

**`ENGINEERING_INCOMPLETE`**

三項 PR Review 缺陷與多項整合缺陷已修復並由 CI 驗證，但「Frontend → API → TaskRuntime → 生成 → Artifact → QC → DB → Playback」整條鏈路尚有兩個**非硬體因素**的工程缺口（見第 9 節）。依任務定義，只有「必須 RTX 5090／真實模型／macOS」才能完成的項目可留待實機，因此不能宣告 `ENGINEERING_COMPLETE_PRE_REAL_MACHINE_READY`。本文件亦不是 `RELEASE_READY`。

## 1. Branch / HEAD / 遠端同步

| 項目 | 值 |
|---|---|
| Repository | `kevin781130-netizen/printfilm` |
| Branch | `universal-director-resume`（未動 `main`、未合併 PR、未 force push） |
| 起始基準 HEAD | `5ec6ae4c2e6843a47aa8b97a4c0eec0863764c84`（開工時重新確認遠端仍為此值） |
| 本批 Commits | `7930a2d` → `d86d855` → `3b2fae3` → `7a01041` |
| 驗證時遠端 HEAD | `7a01041895b452d5b014e20306250768a22eace4` |
| PR | [#1](https://github.com/kevin781130-netizen/printfilm/pull/1) `universal-director-resume` → `universal-director`，open、非 draft、mergeable |

每次 push 後皆以 `git rev-parse HEAD origin/universal-director-resume` 核對本地與遠端 SHA 一致。

> 本文件本身於 `7a01041` 之後提交；以 `git log -1 -- docs/FILMPRINT_FINAL_ACCEPTANCE.md` 取得其 SHA。

## 2. 三項 Codex Review 關閉證據

| Thread | 判定 | 處置 | 回歸測試 |
|---|---|---|---|
| P1-A `gpu_lease.py:1535` Reconcile 後 asyncio.Lock 殘留 | 現行程式已無獨立 `asyncio.Lock`；`_active_leases` 是唯一所有權來源，原缺陷結構上不存在。**無需改程式**，以確定性測試鎖定行為 | 新增 4 個測試 | `tests/test_gpu_lease.py`：到期 reconcile 後新 acquire 成功且舊持有者遲到釋放不影響新 lease；未到期存活租約與 handoff 預留（`expires_at==0`）不被回收；等待中 Worker 於回收後取得並於重啟後狀態一致；reconcile 與 release 併發冪等 |
| P1-B `production_pipeline.py:367` Previs 路徑越界 | **真實缺陷，已修** | `validate_shot_id` 白名單 `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`（於建立分鏡與渲染兩處皆驗）；`_confined_path` 對 resolve 後路徑做目錄邊界檢查；檔名加隨機尾碼不覆寫舊 Artifact | `tests/test_uni04_previs_hardening.py`：`../`、`x/../../escaped`、絕對路徑、`C:\`、`a\b`、`.`/`..`、空白、過長、NUL 等 16 種輸入 + 正常 ID + symlink 輸出目錄；亦經正式 HTTP MCP 端點驗證 400 `INVALID_SHOT_ID` |
| P2-A `production_pipeline.py:388` Previs 變更未使影片失效 | **真實缺陷，已修** | Previs SHA256 改變時舊影片標記 stale（紀錄與檔案保留）、舊 Previs 存入 `previs_history`；`resume_production` 以 previs SHA256 + 分鏡修訂比對（防禦縱深，stale 旗標缺失亦判失效）；`record_video_output` 新增 `expected_previs_sha256` / `expected_storyboard_revision` 拒收晚到的舊版輸出（`STALE_VIDEO_OUTPUT`） | 同上檔：改 scene_spec 後 `complete/qc_complete=False`、`needs_video`；重新生成後恢復；相同畫面重渲不誤判；重開專案 + 單鏡重生成不影響他鏡 |

另外 4 個 thread 已被標為 outdated，逐一重新核對：

| Thread | 現況 |
|---|---|
| `mcp_server.py` 非規範 `type:"json"` 內容 | **原先仍存在**（outdated 標記不實），本批已修：只輸出 `text` 區塊 + `structuredContent`；既有測試原本斷言該非規範格式，已據此更新 |
| `ark.py` 同步影片結果被丟棄、發明不存在的 task ID | **原先仍存在**，本批已修（見 §5） |
| `local_video_provider.py` 429/5xx 讓上游任務變終態 | 已解：非 2xx 與無法確認的回應一律映射 `unknown` 並保留 Lease（`test_ark_poll_resilience.py`、`test_video_task_lifecycle_gpu_lease.py` 覆蓋） |
| `production_pipeline.py` 生產資產 key 與 DB `assetId` 衝突 | 已解：節點使用 `productionAssetId`，不寫 `assetId`；DB-backed 寫入由 E2E 驗證 |

> 我未在 GitHub 上回覆或 resolve 任何 thread（未被要求）；thread 在 GitHub 上仍顯示 unresolved，需由你決定是否關閉。

## 3. 本批修改摘要

- `production_pipeline.py`：路徑防護、Previs 版本失效、影片新鮮度判定。
- `mcp_server.py` / `api/admin/mcp.py`：規範化 `tools/call`；`initialize` 版本協商（2025-06-18 / 2024-11-05）；`ping`；`notifications/*` 回 202（真實 MCP client 握手必送，先前會得到 400）；新增 `production_prepare_video`（唯讀）與 `production_record_video`（寫入，媒體檔限專案目錄內純檔名、強制 ffprobe QC）。
- `ark.py` + 新增 `local_video_sync_results.py`：本地影片同步完成的終態結果原子持久化，poll／fetch／重啟後可交付同一份成品；持久化失敗則釋放 Lease 並拒絕。
- CI：納入新測試、安裝 ffmpeg（見 §4 的發現）、E2E 改用 PostgreSQL、`-rs` 顯示 skip 原因。
- 文件：BACKLOG / ROADMAP 已同步（`ENGINE_CONTROLLER_PROTOCOL.md` 契約未變更，未修改）。

## 4. 測試結果

### GitHub Actions run [47747593307](https://github.com/kevin781130-netizen/printfilm/actions/runs/47747593307)（SHA `7a01041`）— 全部 success

| 範圍 | 結果 |
|---|---|
| Backend（`universal-director-validation.yml` 的 32 個測試檔，PostgreSQL 16 service） | **331 passed, 2 skipped, 0 failed**，19.69 s |
| Admin `npm test` + `npm run build` | 54 tests pass；build 成功 |
| Frontend `npm test` + `npm run build` | 通過；build 成功 |

2 個 skip 均為既有且合理：`test_gpu_lease.py:322`（Windows kernel32 專屬）、`test_live_local_agent_acceptance.py:46`（需實機 LM Studio）。

### 本機（Linux、Python 3.13、本機 PostgreSQL 16.15）

- 同一份 CI 清單：331 passed, 2 skipped（15.5 s）；`test_uni06_stage4_http_e2e.py` 另在 `E2E_DATABASE_URL=postgresql+asyncpg://…` 下單獨通過兩次（重跑不污染共用庫）。
- **Admin / Frontend 的 `npm test` 本機未取得結果**：本機 `npm test` 超過 10 分鐘，我中止了它。Admin／Frontend 的證據僅來自上述 CI。
- 未跑 Python 3.12（CI 使用的版本）；本機 3.13 且因 `oss2`/`crcmod` 無法編譯，安裝時略過 `oss2`（測試不需要）。

### 過程中發現並修正的驗證缺口

首次 CI 顯示 `330 passed, 3 skipped`：新增的 Stage 4 E2E 因 runner 沒有 ffmpeg 被**靜默跳過**，亦即 CI 上「真實 ffprobe/解碼 QC」原本未被執行。已於 workflow 安裝 ffmpeg 並加 `-rs`，重跑後為 331 passed / 2 skipped，E2E 實際執行。

## 5. 呼叫鏈審計結果（逐層）

| 層 | 結論 | 證據 |
|---|---|---|
| Model Readiness | 已接線：本地圖片與影片正式派發皆先 `/models` 預檢，失敗回 `MODEL_NOT_READY` 並釋放 Lease，UNAVAILABLE 不會報 AVAILABLE | `ark.py:ensure_local_model_available`；`test_ark_localai_image_dispatch.py`、`test_local_video_provider.py` |
| Engine Hooks / Controller | 已接線：`main.py` 啟動註冊；未配置時 hook 拋 `ENGINE_HOOK_NOT_CONFIGURED`，不回假成功；嚴格驗證 `ok`/`LOADED`/`UNLOADED`/`RELEASED`；重啟降級 `UNKNOWN` | `engine_hooks.py`；`test_p2_05_engine_hooks.py`、`test_engine_controller.py`。僅以 Mock／子進程驗證，**非真實 GPU** |
| Video Lifecycle | 上游 Task ID 保留；非 2xx／無法確認一律 `unknown` 保留 Lease；僅上游終態才釋放；local timeout 與 upstream failure 區分；**同步完成**路徑本批補齊 | `test_video_task_lifecycle_gpu_lease.py`（新增 4 例：同步成功/失敗、重啟後交付、持久化失敗） |
| Artifact / QC | 本地圖片：PNG signature + 解碼 + SHA256；本地影片：`save_video_assets_from_result` 內 ffprobe（format/nb_frames/codec/fps）+ 首幀解碼；預設 `NOT_RUN`，不會誤報 PASS | `test_uni05_continuity_qc.py`、`test_uni06_stage4_http_e2e.py`（真實 ffmpeg 產出 MP4） |
| Production Pipeline | Stage 1–3 與 Stage 4（prepare/record）可經 HTTP MCP 對 DB-backed Canvas 完整走通；Project ID 隔離、版本不錯配、舊輸出拒收、單鏡重生成不影響他鏡 | `test_uni06_stage4_http_e2e.py`（SQLite 與 PostgreSQL） |
| MCP | HTTP JSON-RPC 2.0、admin 驗證、預設唯讀、顯式 `project_id`、`text`+`structuredContent`、DB-backed Canvas、握手完整 | `test_uni06_mcp_server.py`、E2E |
| PostgreSQL | E2E 在 PG 16 上通過；樂觀鎖版本衝突回 409；新 DB session 讀回持久化文件（模擬重開專案） | E2E 末段 |
| Frontend / Admin | Runtime status 由 `/api/capabilities/runtime-status` 取得；Admin GPU Lease 面板顯示載入錯誤與 Residency/Audit | CI Admin 54 tests、Frontend tests（既有，本批未改動前端） |

## 6. P0–P4 完成矩陣

| 優先級 | 項目 | 狀態 |
|---|---|---|
| P0 | 三項 PR Review（P1-A/P1-B/P2-A） | 完成（見 §2） |
| P1 | 呼叫鏈審計 A–G | A、B、C、D、F、G 完成；**E（Production Pipeline）部分完成**：缺口見 §9 |
| P2 | 定向驗收（清單內 15 個後端測試檔 + Admin + Frontend） | 完成，0 failed（CI） |
| P3 | GitHub 收斂（commit/push/SHA 核對/文件同步） | 完成 |
| P4 | 實機驗收 | 未執行（§7） |

## 7. 尚未完成的實機驗收（全部 `NOT_RUN`／`EXTERNAL_BLOCKED`）

| # | 項目 | 狀態 |
|---|---|---|
| 1 | RTX 5090 真實 FLUX 生圖 | EXTERNAL_BLOCKED |
| 2 | RTX 5090 真實影片生成 | EXTERNAL_BLOCKED |
| 3 | Image → Video → Image VRAM Handoff | EXTERNAL_BLOCKED |
| 4 | 兩個獨立 Worker 的 GPU 互斥（真實 GPU） | EXTERNAL_BLOCKED（Lease 層已有多進程測試，非實機） |
| 5 | 真實取消、逾時、重啟恢復 | EXTERNAL_BLOCKED |
| 6 | PNG / MP4 真實模型 Artifact QC | EXTERNAL_BLOCKED（QC 邏輯已以 ffmpeg 合成素材驗證，非模型產物） |
| 7 | Project Reopen / Resume / Playback（真實瀏覽器） | NOT_RUN |
| 8 | 新 GGUF 匯入與推論 | EXTERNAL_BLOCKED |
| 9 | MCP 外部 Client 真實連線 | NOT_RUN（HTTP 傳輸以 httpx 測過，未用真實 MCP SDK client） |
| 10 | macOS 遠端 Frontend 控制 | EXTERNAL_BLOCKED |
| 11 | 長時間 Soak | NOT_RUN |

## 8. 設計邊界（如實記錄）

- GPU Lease TTL：非 upstream-tracked 租約（本地圖片）TTL 到期且 owner 存活時仍會被 `reconcile` 回收（防 hung worker 永久佔用）；影片租約則保留至上游終態確認。
- `resume_production.complete` 只表示階段齊備；`qc_complete` 才表示全部影片通過 QC。正式 MCP 寫入路徑不接受僅有 URL 的影片。
- 先前 200 + 頂層 `error` 的提交回應會保守保留 Lease（`MANUAL_RECOVERY_REQUIRED`），本批未改動。

## 9. 使狀態為 INCOMPLETE 的工程缺口（非硬體因素）

1. **Stage 4 沒有自動派發／回寫**：`production_prepare_video`／`production_record_video` 需由外部 MCP Client 或人工呼叫；`TaskRuntime` 影片任務完成後不會自動把成品 QC 並寫回 canvas 的 shot（`record_video_output` 在 app 內只被 MCP 端點呼叫）。
2. **前端／Admin 沒有四階段產線控制介面**：`frontend/src`、`admin/src` 無任何引用 production 狀態或 Stage 4 的程式碼；內部 Agent 工具（`agent/tools.py`）也不含 `production_*` 工具。因此「Frontend → API → … → Playback」目前只有 canvas 播放端，沒有從前端驅動產線的入口。

兩者皆需設計取捨（回寫 hook 放在 `poll_generation_video` 或 `materialize_results`、計費與取消語義、前端入口形式），且 Stage 4 回寫最好在可取得真實引擎回應後驗證，我未擅自擴張。

## 10. 下一步唯一需要人工執行的事項

**決定是否由我接著補齊 §9 兩個缺口**（建議順序：先做 TaskRuntime 完成後自動 QC＋回寫 canvas，再補前端狀態／觸發入口）。補齊且 CI 全綠後，狀態才可升為 `ENGINEERING_COMPLETE_PRE_REAL_MACHINE_READY`，然後才輪到 §7 的實機驗收。
