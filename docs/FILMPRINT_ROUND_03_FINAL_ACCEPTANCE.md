# FILMPRINT Round 03 FINAL — 全系統穩定性驗收（脫敏版）

- Git：分支 `feat/model-library-bootstrap-20261207`，HEAD `9df75df`（與預期 `9df75dfaa8941beac5573c46bb374e1dd9e9f0ee` 一致）；工作樹僅有未追蹤的 `docs/FILMPRINT_ROUND_03_FREEZE_DIAGNOSTICS.md` 與本檔，**無程式碼變更**。
- 環境：Windows 11 Pro Build 26300、RTX 5090 32GB（驅動 616.64 已重新核實）、RAM 64GB、Python 3.12.12、PostgreSQL 16.16、PowerShell 5.1。本輪全程**非管理員**。
- 測試日：2026-12-09 22:19–22:54（本機時間）。證據位於本機 `.work/real-machine/diagnostics/freeze-round03/`（已被 `.gitignore` 排除，不上傳）。

## 最終判定

| 項目 | 判定 |
|---|---|
| PRINTFILM_STABILITY | **INCOMPLETE** |
| WINDOWS_GRAPHICS_STABILITY | **INCOMPLETE** |
| FREEZE_ROOT_CAUSE | **PARTIALLY_ISOLATED** |
| S7_RESUME | **BLOCKED** |
| 整體 | **`STABILITY_ACCEPTANCE_INCOMPLETE`** |

未達 `ZERO_MODEL_HEADLESS_STABILITY_PASS`：Backend 至 Headless Chromium 的階段沒有執行，原因見下。**不得據此宣稱整機當機已修復或已確認根因。**

## 為什麼停在這裡（安全停止條件，不是工程失敗）

Phase 01 的「LM Studio 無外部客戶端自動載入」閘門在本機**無法維持**：

| 時間 | 事件 |
|---|---|
| 21:51:06 | 卸載 44.5 GB 模型後 4 分 12 秒，外部客戶端觸發 JIT 重新載入 |
| 22:30:26 | 外部客戶端載入另一個 10.7 GB 模型（導致 Round 03D 中止） |
| 22:41 | 同一模型被約每秒一次的請求使用（有人／程序正在工作） |
| 22:47:10 | 閒置 189 秒後正常卸載該模型；之後 5 分鐘觀察中 |
| 22:50:06 | 卸載後 2 分 40 秒再次 JIT 載入，並開始約每秒一次的 `chat/completions`（約 60+ 次／分鐘持續 > 1 分鐘） |

事後以程序樹確認：發出請求的是本機上**另一個自動化會話**（在另一個專案的 UAT 虛擬環境中執行測試腳本），不是 PRINTFILM，也不是本輪的任何程序。依 Phase 11「外部客戶端重新載入模型 → 立即停止受影響測試」，我沒有啟動 PRINTFILM 服務堆疊與瀏覽器測試，也沒有干預那個會話。此刻可用 RAM 約 25 GB、C: 約 31 GB，**沒有觸發任何資源類停止條件**；僅是「零模型」這個隔離變數無法被保證。

## 驗收矩陣

| Gate | 狀態 | 證據／條件 |
|---|---|---|
| G01 Windows Resource Baseline | **PASS** | 無模型基線 #1（22:21–22:26，n=11）：可用 RAM 42.9 GB（42.3–43.8）、Commit 30.7 GB、`pages/sec` 恆為 0、VRAM 1.6 GB；基線 #2（22:47–22:50，n=6）：可用 RAM 40.5 GB、CPU 平均 20%（0–36）、GPU 54 W、41–42 °C、DWM 工作集 100 MB。`r03d_gate_observe.csv`、`final_g03_baseline.csv` |
| G02 C Drive Capacity | **PASS（附註）** | 31.6 → 30.9 GB。≥ 30 GB 目標達成，但 22:20 後仍每 30 分鐘緩降約 0.6 GB，**寫入來源未識別**；先前 21:41–22:05 曾 6.8 → 3.6 GB（見 03B/03C） |
| G03 Zero Model Isolation | **BLOCKED** | 見上節；兩次嘗試卸載皆被外部客戶端在 4 分 12 秒、2 分 40 秒內重載。`final_g03_baseline.csv` 末 5 筆、LM Studio 日誌 |
| G04 PostgreSQL | **PASS** | 服務 Running；Preflight 連線 `printfilm_uat` 成功（server_version_num=160016）；`r03d_logs/r03d_preflight.txt` |
| G05 Database Schema | **PASS** | 22:29 `prepare_media_schema.py` 與 `--check` 皆成功、備份 0.6 MB 寫入；`staged_launch.log` |
| G06 Engine Controller | **BLOCKED（部分）** | 22:29 啟動並通過健康檢查（工作集 51 MB、日誌 10 行僅 `/health`／`/status`、不載模型）；僅觀察 30 秒，低於要求的 2 分鐘，被外部載入中止 |
| G07 Backend | **NOT RUN** | — |
| G08 Scheduler & Poller | **NOT RUN** | — |
| G09 Frontend | **NOT RUN** | — |
| G10 Admin | **NOT RUN** | — |
| G11 Authentication Boundary | **NOT RUN** | — |
| G12 Headless Software Rendering | **NOT RUN** | 探測器已審計並自測（見下），尚未首次對 PRINTFILM 執行 |
| G13 Browser Resource Stability | **NOT RUN** | — |
| G14 API Stability | **NOT RUN** | 僅有 Round 03 的歷史後端日誌（21:08–21:21 benign），**不算本輪驗收** |
| G15 GPU Rendering Isolation | **NOT RUN** | — |
| G16 DWM Stability | **PASS（觀察性）** | DWM PID 在 22:29–22:50 不變；監控 73 分鐘句柄 2185–2381、工作集 81–113 MB 無上升趨勢；72 小時無 DWM 相關錯誤。**僅限無 PRINTFILM 渲染的條件** |
| G17 NVIDIA Driver Events | **PASS（72 小時視窗）** | 72h 無 Display 4101／nvlddmkm／WHEA 新增；歷史 nvlddmkm 事件僅在 2026-10-15、10-19 |
| G18 Memory Leak Check | **NOT RUN** | 只對 DWM 有觀察；PRINTFILM 與 Chrome 未測 |
| G19 Process Cleanup | **PASS（限本輪範圍）** | 03D 啟動的 4 個服務以原腳本 `stop` 停止、9100/8000/5173/5174/9333 無監聽、無殘留 chrome profile；探測器清理函式自測通過 |
| G20 Sustained Stability（≥ 15 分鐘） | **NOT RUN** | — |
| G21 Desktop Browser Acceptance | **NOT RUN** | 人工閘門，未批准不得觸發 |
| G22 Windows Graphics Capture Acceptance | **NOT RUN** | 人工閘門，未批准不得觸發 |
| G23 Freeze Root Cause Evidence | **FAIL（尚無確證）** | 見「當機證據」；無捕捉到當機瞬間、無重現 |

## 當機時間線與 Windows 事件分析（新增／修正）

**整份 System 日誌（2026-09-17 起，83 天）：**

- **沒有任何 Kernel-Power 41、EventLog 6008、BugCheck 1001**。也就是說，這段期間沒有紀錄顯示發生過硬重啟或藍屏。這與「卡死後自行恢復」或「卡死後登出」吻合，不吻合「藍屏重開機」。
- WHEA-Logger 僅 2 筆「已修正的硬體錯誤」（09-19、09-23）。
- nvlddmkm：10-15（1 筆）、10-19（3 筆 ID 153 + 240 筆 ID 13，同一秒）；**10-19 之後兩個月沒有**。訊息文字非管理員無法解析。
- 72 小時內 WER 的「BlueScreen／LiveKernelEvent」計數是舊佇列（1–8 月，最後 08-15）的重複記錄，不是新事件（已於前一份報告說明）。

**`volmgr 45/46`（傾印驅動載入失敗）：** 首次出現 **2026-10-23 11:08:57**，此前沒有；`DumpStack.log.tmp` 同日 11:08:49 被重寫。目前分頁檔設定為系統管理的 `?:\pagefile.sys`，實際只存在 E:，C: 無分頁檔；BitLocker 保護為關閉（`dumpfve` 不應是原因）。**SUSPECTED**：自 10-23 起分頁檔不在開機槽，導致系統無法寫出傾印——因此 10-23 之後若發生 BugCheck，會沒有 dump／WER 報告。這項推論**未經分頁檔變更驗證**（需使用者批准）。注意：即使無 dump，BugCheck 後重開機仍會留下 Kernel-Power 41，而日誌中沒有。

**四次異常登出（11:04、17:53、21:00、21:21）：** 每次皆為 Secure Trustlet 停止 → `Winlogon 7002/7001` → `Win32k 263`。事前 3 分鐘無共同前兆（17:53 之前完全沒有事件；21:00 前有兩個音訊裝置被 surprise-removed；21:21 前為 Python AppX 程序建立）。Security 4647／4634 因權限被阻擋，**原因仍未判定**，不能歸因於當機或 PRINTFILM。

**資源類（本輪取樣，21:41–22:54，n=212）：** `LOW_MEM`（可用 < 6 GB）91 筆**全部**發生在 44 GB 模型常駐期間（21:41–22:19）；最低可用 RAM 0.76 GB；`pages/sec` 峰值 24,781；GPU 溫度最高 62 °C、功耗最高 411 W（推論時）。卸載後可用 RAM 回到 40+ GB。

**圖形子系統（唯讀）：** dxdiag：兩個 144 Hz 輸出（同一台 PBP 螢幕）均由 RTX 5090 驅動；Intel 內顯未驅動任何螢幕；MPO 3 層可用（`OverlayTestMode` 未設定＝預設）；HDR 不支援；`HwSchMode`／`Tdr*` 未設定（預設）。HAGS 實際狀態、G-SYNC／VRR、DirectComposition 狀態**無法以非管理員唯讀方式確證，記為 NOT VERIFIED**。運行中的疊加層：NVIDIA Overlay、Epic EOS Overlay、Steam WebHelper、Console 1 OSD；Xbox `GameDVR_Enabled=1`。Parsec Virtual Display Adapter 狀態為 Error。

## 資源比較

| 條件 | 可用 RAM | Commit | VRAM | `pages/sec` | 備註 |
|---|---|---|---|---|---|
| 44.5 GB 模型常駐（mlock） | 0.75–3.9 GB | 74–78 GB | 17–19 GB | 至 24,781 | 全部 91 筆 LOW_MEM |
| 無模型 | 40–46 GB | 28–33 GB | 1.3–1.9 GB | 0（尖峰 ≤ 4,723） | 基線 |
| 10.7 GB 模型常駐 | 25–26 GB | 52–53 GB | 12.4–13.5 GB | 0 | 無 LOW_MEM |

## PRINTFILM 穩定性結論

- 已有的證據（Round 03）：後端 21:08–21:21 運行期間無輪詢風暴、無模型載入、無對 `:1234` 的呼叫；前端靜態審計無 WebGL／影片自動播放；啟動腳本不載入模型。本輪新增：Engine Controller 啟動不載入模型且不輪詢（30 秒）。
- 但這些**不足以**判定 PRINTFILM PASS：Backend、Frontend、Admin 在本輪沒有實機驗收，前端實機渲染從未測試。**狀態：INCOMPLETE，無程式缺陷證據。**

## 已確認的程式缺陷

**無。** 沒有程式碼修改，沒有新增測試，沒有 Commit／Push。

## 本輪對診斷工具的修正（非專案程式碼，位於 gitignored `.work/`）

`cdp_probe.py` 首次執行前審計發現三個問題並修正：(1) 看門狗每收到一則 CDP 訊息就 fork 一次 PowerShell，高訊息率下自成負載 → 改為至少間隔 2 秒；(2) 沒有清掃本次 profile 殘留的 Chrome 子程序 → 新增 `sweep_orphans()`（只比對本次 `--user-data-dir`、排除自身）；(3) 未檢查 9333 埠是否已被占用，可能連到使用者別的 DevTools 實例 → 佔用即拒絕執行。以無害的 `cmd/ping` 程序樹自測（`selftest_probe_helpers.py`）：取樣、節流、程序樹終止、孤兒清掃皆符合預期。探測器必須用專案 venv 的 Python 執行（`python -I`）。

## 已排除的原因（附適用條件）

- Windows 硬體層級 GPU 故障：在閒置與推論條件、72 小時視窗內無 WHEA／TDR／驅動重置；**未做壓力測試（依規定）**。
- 跨 GPU（Intel + NVIDIA）顯示：兩個輸出都在 RTX 5090。
- PRINTFILM 後端／啟動腳本造成輪詢風暴或載入模型：僅限 21:08–21:21 那次運行與本輪 Controller 30 秒。

## 尚未確認的原因

1. 實體記憶體被 mlock 耗盡 + 換頁（**SUSPECTED，最強**；可重現「載入＝壓力、卸載＝解除」，但尚未與當機瞬間綁定）。
2. 使用者**曾在沒有載入模型時當機**——這代表 RAM 耗盡不是唯一原因；圖形路徑（DWM／Chromium GPU／疊加層／Windows 擷取／PBP 雙輸出）**NOT VERIFIED**。
3. 分頁檔不在開機槽，使 10-23 起的 BugCheck 不留 dump（**SUSPECTED**）。
4. 四次登出的原因（需管理員 Security 日誌）。
5. C: 持續緩降的寫入來源。
6. 儲存裝置 SMART（需管理員）。

## 剩餘風險

- LM Studio 是共用資源：另一個自動化會話會持續載入模型，使本機實際處於「44 GB 常駐 → 可用 RAM < 1 GB」的狀態隨時重現。
- 目前沒有任何傾印機制可用。
- 尚無任何 PRINTFILM 前端的實機渲染證據。

## 是否適合恢復 S7

**BLOCKED。** 在完成 Backend／Frontend／Admin 的無模型實機驗收，並確認 LM Studio 不會被其他客戶端搶佔之前，不建議恢復。

## 需要使用者決策／批准

1. 暫停另一個使用 LM Studio 的自動化會話一段時間（約 30 分鐘），讓我重新執行 Phase 04–09（無模型）。這是恢復驗收最直接的條件。
2. 若無法暫停：是否接受在「外部 10.7 GB 模型常駐、可用 RAM 25 GB」的條件下進行 Backend→Headless 測試，並在報告中明確標示非零模型條件？
3. 是否批准以下系統層操作（均未執行）：在 C: 設定分頁檔以恢復傾印；LM Studio 取消 mlock／降低 TTL；管理員身分補讀 Security 4647、`Report.wer`、`LiveKernelReports`、SMART。

## 原始證據索引（本機，不上傳）

`.work/real-machine/diagnostics/freeze-round03/`：`metrics-20261209.csv`（持續監控）、`r03b_*`、`r03d_gate_observe.csv`、`final_g03_baseline.csv`、`r03d_stages.csv`、`r03d_logs/`、`staged_launch.log`、`dxdiag.txt`、`cdp_probe.py`／`probe.ps1`／`monitor.ps1`／`selftest_probe_helpers.py`；`.work/real-machine/engines/start_engine_uat_comfy_staged.sh`（帶階段閘門的啟動副本，原腳本未改）。

**未上傳**：Windows 日誌原檔、WER 內容、記憶體傾印、使用者／機器識別、API Key。
