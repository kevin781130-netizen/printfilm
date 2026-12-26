# FILMPRINT Round 03 — 整機卡死診斷報告（脫敏版）

- 基準：分支 `feat/model-library-bootstrap-20261207`，HEAD `9df75df`
- 環境：Windows 11 Pro（Build 26xxx）、RTX 5090 32GB、RAM 64GB、Python 3.12.12、PostgreSQL 16、PowerShell 5.1
- 採集日：2026-12-09（本機時間）。診斷視窗：最近 72 小時。
- 權限：全程**非管理員**執行；需要管理員權限的項目已逐項記錄為「未驗證」，沒有繞過。
- 本輪**沒有**重現當機、沒有做任何壓力測試、沒有修改系統設定、沒有載入任何模型。
- **最終狀態：`FREEZE_CAUSE_PARTIALLY_ISOLATED`**

> 本報告不含：Windows 傾印檔、WER 報告內容、使用者名稱、機器名稱、憑證、API Key。原始採集資料保存在本機 `.work/real-machine/diagnostics/freeze-round03/`（已被 `.gitignore` 排除，不上傳）。

---

## 1. 完整時間線（本機時間，2026-12-09）

| 時間 | 事件 | 來源 |
|---|---|---|
| 03:22 → 03:56 | 乾淨關機（EventLog 6006 + Kernel-Power 109）後重新開機 | System |
| 09:00:35 | 乾淨關機（6006 + 109） | System |
| 10:43:57 | 開機（本次開機持續至今，**期間無任何 BugCheck／Kernel-Power 41／6008**） | System / CIM |
| 11:04:52–11:05:00 | Session 登出→登入（Winlogon 7002→7001）；`Win32k 263`（指標裝置無螢幕資訊） | System |
| 11:32:57 | LM Studio 載入 ~44 GB 模型（JIT） | LM Studio 日誌 |
| 17:53:22–17:53:33 | 第 2 次 Session 登出→登入（同樣成組事件） | System |
| 18:35:15 | LM Studio 再次載入模型 | LM Studio 日誌 |
| 21:00:34–21:00:45 | 第 3 次 Session 登出→登入；21:01:23 `Tcpip 4266`：UDP 暫存埠耗盡（一次） | System |
| 21:08:35–21:08:42 | PRINTFILM Controller／Backend／Frontend／Admin 啟動 | `logs-comfy/*.log` |
| 21:09:44–21:09:56 | 登入頁操作（3 次登入，1 次失敗為密碼錯誤） | backend.log |
| 21:18:10 | 頁面載入（8 個 API 請求，全部 200） | backend.log |
| 21:21:10 | backend.log **最後一筆**請求（正常的 30 秒 `billing/alerts/pending` 輪詢） | backend.log |
| 21:21:39–21:21:53 | 第 4 次 Session 登出→登入；PRINTFILM 各程序隨 Session 結束消失 | System |
| 21:23:36 | LM Studio 載入模型（此時 **PRINTFILM 已不在運行**） | LM Studio 日誌 |
| 21:31:33 | LM Studio 再次載入（客戶端未能識別）；21:32:06 記錄 `Model is unloaded` | LM Studio 日誌 |
| 21:33:31 | Qwen Code CLI 程序啟動；21:33:45 與 21:37:38 的 JIT 載入／重載時間與之吻合（上下文 8192×4 槽 → 111104×1 槽） | LM Studio 日誌／程序清單 |
| 21:41–21:43 | 監控取樣：可用實體 RAM 0.75–1.4 GB、`pages/sec` 最高 ~7000、GPU 正在推論 | `metrics-*.csv` |

**重要限制**：4 次 Session 登出的**原因**無法判定（使用者主動登出？Shell／顯示層重置？）。區分需要 Security 4647 或 LocalSessionManager 事件，前者需管理員權限，後者在本機沒有 session 轉換事件。這 4 次與使用者所述「截圖／開網頁當機」是否為同一件事，**未驗證**。

## 2. Windows 事件紀錄（72 小時）

| 檢查項 | 結果 |
|---|---|
| Kernel-Power 41／EventLog 6008（異常關機） | **0 筆** |
| Display 4101（顯示驅動 TDR） | **0 筆** |
| nvlddmkm 事件 | **0 筆** |
| WHEA-Logger／Kernel-WHEA Errors | **0 筆**（Kernel-WHEA Errors 最新一筆為 2026-09-23） |
| Resource-Exhaustion-Detector（低虛擬記憶體） | 0 筆 |
| Snipping Tool／ScreenClipping／Graphics Capture 錯誤 | 0 筆 |
| Application Hang | 1 筆：Cubase13（12-07 03:26），與本案無關 |
| `volmgr 45/46`（傾印驅動載入失敗） | **每次開機都有**（見第 4 節） |
| 其他錯誤（QuarkUpdater、PRI-Driver、Avira Updater、Cloudflared 等服務） | 與當機無明顯關聯，未深究 |

### 2.1 不要被 WER 的「BlueScreen／LiveKernelEvent」計數誤導

Application 日誌 72 小時內有大量 WER 1001（約 100× BlueScreen 116、350× LiveKernelEvent 141 等），**但它們不是新發生的當機**：

- 每批固定約 48 筆、同一秒寫入，重複出現在約 20 個時間點，與 `ReportQueue` 內 49 個項目相符。
- 事件內附件檔名為舊日期，例如 `WATCHDOG-20260815-2354.dmp`，Problem signature 的 OS 版本為舊 Build（`10_0_26200`，目前系統為 26300）。
- `ReportQueue` 49 個資料夾的建立時間分布於 **2026-01-15 到 2026-08-15**，**8 月 15 日之後沒有新增**。
- Reliability Monitor（72h）沒有任何應用或系統當機記錄。

判斷：這是 WER 反覆重新記錄**卡在佇列中、尚未送出**的舊報告（Report Status 2051），不是 72 小時內的新當機。要 100% 證實需讀取 `Report.wer`，該目錄需管理員權限（已拒絕，未繞過）。

**但歷史本身值得注意**：該佇列顯示今年 1–8 月曾有過 GPU 看門狗類（LiveKernelEvent 141／117／193／1b8）與多種 BugCheck（116 VIDEO_TDR_FAILURE、7f、be、1e、3b）紀錄。目前 NVIDIA 驅動為 2026-08-24 發行，**晚於最後一筆佇列報告（08-15）**。這只是時間上的巧合，不能據此宣稱驅動更新修好了舊問題。

## 3. GPU／Driver／硬體資源證據

| 項目 | 值（取樣當下） |
|---|---|
| GPU／Driver | RTX 5090，驅動 616.64（32.0.16.1664，2026-08-24），WDDM 3.2 |
| 溫度／功耗 | 閒置 42 °C／~55 W；推論中 47 °C／~105 W（上限 575 W） |
| PCIe | Gen5 x16（目前＝最大），未降速 |
| VRAM | 閒置時 ~1.3 GB（使用者所述）；LM Studio 載入模型後 15–19 GB |
| 顯示 | 單台 Samsung C49HG9x（PBP 模式，系統視為 2 個 1920×1080@144Hz），**兩個輸出都由 RTX 5090 驅動**；Intel 內顯 `Current Mode: Unknown`（沒有驅動任何螢幕）→ 跨 GPU 顯示不成立 |
| 其他顯示轉接器 | Parsec Virtual Display Adapter 狀態為 **Error**（2024 年驅動） |
| 實體 RAM | 63.4 GB；採樣時可用 **0.75–3.9 GB** |
| Commit | 已用 ~76 GB／上限 ~117 GB（未耗盡） |
| 分頁檔 | 系統管理，**僅在 E: 槽**（約 54 GB），C: 無分頁檔 |
| **C: 剩餘空間** | **約 6.8 GB／931 GB** |
| 磁碟健康 | 3 顆 SSD 皆 Healthy／OK；SMART 可靠度計數器需管理員權限（**未驗證**） |
| TDR／HAGS 登錄值 | `HwSchMode`、`Tdr*` 皆未設定（預設值）；HAGS 實際狀態 **未驗證** |

## 4. 另一個結構性問題：藍屏時不會留下傾印

`CrashDumpEnabled=3`（小傾印），但分頁檔只在 E:，C: 無分頁檔，且 C: 剩 ~6.8 GB。每次開機都記錄 `volmgr 45`（無法載入 crash dump driver）與 `46`（傾印初始化失敗）。**後果：若發生 BugCheck，系統很可能寫不出傾印**，之後也就看不到 `Minidump`。`C:\Windows\Minidump` 與 `MEMORY.DMP` 目前都不存在；`LiveKernelReports` 需管理員權限（拒絕存取）。這意味著「沒有傾印」不能當作「沒有 BugCheck」的證據；但 72 小時內也沒有 Kernel-Power 41／6008，兩者合併仍顯示視窗內沒有整機硬重啟。

## 5. PRINTFILM 程序審計

| 檢查項 | 結果 |
|---|---|
| 啟動腳本是否載入模型 | **否**。腳本只啟動 Controller（9100）、Backend（8000）、Frontend（5173）、Admin（5174），做 `pg_dump`、`prepare_media_schema.py` 與 `--check`；沒有 `lms load`、沒有 ComfyUI／sd-server 自動啟動（sd-server 為 Controller 依需求才啟動） |
| 等待迴圈是否有界 | 是（`wait_http` 有 timeout 且偵測服務死亡即中止） |
| 高頻 `nvidia-smi` | 否。僅腳本內單次，及 Controller 在處理 `/status` 時呼叫 |
| 輪詢風暴／無限重啟 | **否**。13 分鐘（21:08–21:21）內僅數十個請求，其中穩定的 30 秒 `billing/alerts/pending` 為前端設計行為 |
| Vite HMR 異常 | 否（frontend／admin 日誌各僅啟動訊息） |
| 資料庫連線耗盡 | 否（無相關日誌） |
| 開頁即觸發推論 | **否**。PRINTFILM 運行的 21:08–21:21 期間，LM Studio 日誌**沒有任何請求** |
| 對 LM Studio（:1234）的呼叫 | 後端對 `/v1/models` 的探測只針對 Engine Profile（8090／18090／8188 等），沒有任何程式碼目標指向 :1234 |
| 孤兒／重複程序 | 目前 PRINTFILM 相關程序為 0（隨 Session 登出結束），沒有殘留 |

## 6. 瀏覽器及渲染審計（靜態）

- 前端**沒有** Three.js／WebGL／WebGPU／React-Three 依賴；導演編輯器使用 2D Canvas，`requestAnimationFrame` 只在播放／錄製時執行且有 cleanup。
- 首頁／登入頁：僅有一個純 `transform` 的 CSS 動畫（`.ink-wash`，14 秒），沒有影片自動播放、沒有 Canvas。
- `App.tsx` 靜態匯入所有頁面（僅 Marketplace 為 lazy）：造成首包較大，但**只載入程式碼，不會渲染 Studio 或 GPU 內容**。屬於效能優化機會，**沒有證據顯示與當機相關**，本輪不修改。
- 定時器：`BillingAlertHost` 30 秒、`PrintfilmStudioPage` 2／4 秒（僅 Studio 頁掛載時）、其餘為低頻；沒有發現無限重試。
- 瀏覽器：Chrome 與 Edge 皆啟用硬體加速（預設）。**未做實機瀏覽器渲染測試**。
- 圖形疊加層／擷取鉤子（正在運行）：NVIDIA Overlay（5 程序）、Epic EOS Overlay（4）、Steam WebHelper（7）、Console 1 OSD；Xbox `GameDVR_Enabled=1`、`AppCaptureEnabled=1`。**這些只是候選，沒有任何失敗證據**。

## 7. 根因分類

| 類別 | 狀態 | 依據 |
|---|---|---|
| A. PRINTFILM 程式缺陷（後端／啟動腳本） | **RULED OUT IN TESTED CONDITIONS** | 21:08–21:21 實際運行日誌與程式碼審計均無輪詢風暴、模型載入、GPU 操作 |
| A'. PRINTFILM 前端實機渲染 | **NOT VERIFIED** | 只做了靜態審計；因第 H 項的安全門檻未執行無頭／桌面瀏覽器測試 |
| B. Browser GPU Process | NOT VERIFIED | 72h 無 Chromium 當機事件；無重現 |
| C. NVIDIA Driver | NOT VERIFIED | 72h 無 TDR／nvlddmkm／LiveKernelEvent 新事件；歷史佇列只能說明 1–8 月有過問題 |
| D. Windows DWM | NOT VERIFIED | 無 DWM 事件；登出事件原因未明 |
| E. Windows Graphics Capture | NOT VERIFIED | 未重現截圖；無 Snipping Tool 事件 |
| F. Overlay 衝突 | NOT VERIFIED（候選） | 有多個疊加層，但無失敗證據 |
| G. GPU 硬體不穩定 | RULED OUT IN TESTED CONDITIONS | 閒置／推論時溫度、功耗、PCIe 正常、72h 無 WHEA；**未做壓力測試**（依規定） |
| **H. RAM／Commit／Pagefile** | **SUSPECTED（最強）** | 見第 8 節 |
| I. 儲存裝置 | SUSPECTED（C: 空間不足）／NOT VERIFIED（裝置健康度需管理員） | C: 僅 6.8 GB；`volmgr 45/46` |
| J. 電源或其他硬體 | NOT VERIFIED | 無 Kernel-Power 41 |
| **整體** | **沒有任何項目達到 CONFIRMED** | 沒有捕捉到當機瞬間，也沒有重現 |

## 8. 最強嫌疑：實體記憶體被鎖定耗盡（SUSPECTED，非 CONFIRMED）

觀察到的事實：

1. LM Studio 以 `--load-mode mmap+mlock` 載入約 44.5 GB 的模型（`--n-gpu-layers 23`，部分層留在 CPU），`llama-server` 工作集 ~40–44 GB，**鎖定在實體 RAM**，不可換出。
2. 此時實體可用記憶體僅 **0.75–3.9 GB**（64 GB 機器），記憶體壓縮 ~0.8 GB，`pages/sec` 尖峰 ~7000，CPU 約 40%。
3. 載入／重載由**外部客戶端**的 JIT 請求觸發（`/v1/chat/completions`），今天共 7 次、晚間 21:23–21:37 就有 4 次；21:33 之後的兩次與 Qwen Code CLI 啟動時間吻合，且上下文／平行槽數不同（8192×4 → 111104×1）導致重載；更早的載入客戶端未能識別。**LM Studio 日誌顯示這些請求都不是來自 PRINTFILM（其運行期間零請求，且程式碼無 :1234 目標）。**
4. 分頁檔只在 E:（同一顆碟也存放模型），C: 只剩 ~6.8 GB，且當機傾印驅動無法載入。

這個狀態下，開新瀏覽器分頁或啟動截圖元件需要新記憶體，系統必須回收 standby／換頁，確實可能造成長時間無回應。**但**：(a) 前 3 次登出（11:04、17:53、21:00）發生時，我沒有證據顯示當時模型是否已載入；(b) 21:08–21:21 PRINTFILM 運行時 LM Studio 沒有請求，模型是否常駐未知；(c) 登出事件的原因未知。因此這是「與症狀吻合、且現在正在發生的風險」，**不是已證實的因果**。

## 9. 實際修復

**無。** 本輪沒有找到有證據支持的 PRINTFILM 程式缺陷，因此**沒有修改任何程式碼、沒有新增測試**。依規定，只有在確認 PRINTFILM 缺陷、已修復且測試通過後才建立 Commit。

## 10. 回歸測試

無（無程式碼變更）。

## 11. 尚未排除的原因與剩餘風險

- 記憶體耗盡（第 8 節）：需要在受控條件下，比較「LM Studio 模型已載入」與「已卸載」時開啟 PRINTFILM 網頁／截圖的行為（需使用者批准，可能再次卡死）。
- 4 次 Session 登出的原因（需管理員 Security 日誌）。
- Overlay／擷取鉤子與 Snipping Tool、Chromium GPU Process 的互動。
- HAGS 實際開關狀態、HDR／多螢幕（PBP）行為、Parsec 虛擬顯示卡錯誤狀態。
- 儲存裝置 SMART（需管理員）與 C: 空間不足對 Windows Update、Appx 部署（`80073D27`）、WinRE 服務失敗（Critical）的影響。
- 歷史 GPU 看門狗／BugCheck 紀錄（1–8 月）是否仍可能發生。
- 實機瀏覽器渲染測試**未執行**（因為可用 RAM 長期 < 1.5 GB，低於安全門檻）。

## 12. Commit／Push 狀態

- 無 Commit、無 Push、無 Merge／Rebase／Reset／Clean／Stash、未動 main、未使用 GitHub Actions。
- 本報告為**未提交**的新檔，等待使用者決定是否納入版本控制。
- 背景監控（`monitor.ps1`，20 秒取樣、約 2% 單核）正在運行並持續寫入 `.work/real-machine/diagnostics/freeze-round03/`；停止方式：在該資料夾建立 `STOP` 檔，最長 12 小時自動結束。

## 附：建議（均**未執行**，需使用者批准）

| 建議 | 理由 | 風險 |
|---|---|---|
| 在 LM Studio 取消「Keep Model in Memory／mlock」、降低 CPU 層佔比，或換小於 RAM 餘裕的模型／量化 | 直接解除 40+ GB 實體 RAM 被鎖定 | 低（應用層設定） |
| 避免多個客戶端同時使用不同上下文設定觸發 JIT 重載 | 一晚 4+ 次重載 | 低 |
| 清出 C: 空間（建議 ≥ 30 GB 可用） | 6.8 GB 太低，Windows 更新／WinRE 已失敗 | 低 |
| 在 C: 設置一份分頁檔（或讓系統管理且包含系統槽） | 讓傾印可寫出、不再只依賴 E: | 屬修改系統設定，需批准 |
| 以管理員身份執行：Security 4647、LiveKernelReports、`Report.wer`、`Get-StorageReliabilityCounter` | 補上目前「未驗證」的證據 | 唯讀 |

---

## 13. 增補：Round 03B／03C／03D（2026-12-09 夜間）

### 13.1 Round 03B — 記憶體壓力隔離

使用 `lms unload`（官方 CLI）正常卸載約 44.5 GB 模型後：可用 RAM 1.1 → 46 GB、Commit 78 → 28 GB、VRAM 19 → 1.3 GB，`llama-server` 程序結束，確認 mlock 鎖定的記憶體已實際釋放；觀察 3 分鐘沒有重載。但卸載後 4 分 12 秒，外部客戶端再次送出 `chat/completions`，JIT 自動把同一模型載回，可用 RAM 回到 3.6–5.9 GB。LM Studio 設定：JIT 載入開啟、TTL 3600 秒、預設 context 8192；mlock 來自每次載入的設定（`--load-mode mmap+mlock`）。

→ 這使「RAM 耗盡」從純推測提升為**可重複觀察到的現象**（卸載＝壓力解除、載入＝壓力回來），但仍**沒有**把它與「截圖／開網頁當機」的當下事件綁在一起，狀態維持 **SUSPECTED**。

### 13.2 Round 03C — C: 槽恢復

C: 曾降到 3.58 GB（21:41–22:05 約 25 分鐘內掉 3.2 GB，寫入來源**未找到**）。經使用者批准，只刪除 NVIDIA `DXCache` 中超過 30 天的著色器快取：548 個檔案、27.99 GB，略過 12 個被占用檔案；C: 恢復為 31.57 GB。未觸碰取樣庫、音訊資源、VERA、AI 模型、Conda、專案、Downloads、CrashDumps 與任何診斷證據。

### 13.3 Round 03D — 無模型隔離驗證（**未完成，安全停止**）

| 階段 | 結果 | 資源／備註 |
|---|---|---|
| 前置閘門（C: ≥ 30 GB、無客戶端、模型已卸載、RAM ≥ 16 GB、5 分鐘無 JIT 重載） | **PASS** | C: 31.58 GB、可用 RAM 42–44 GB、11 次取樣無重載、無 Display／nvlddmkm／WHEA 事件 |
| 1. Windows 閒置基線 | **PASS** | CPU 4%、可用 RAM 42.3 GB、VRAM ~1.5 GB、GPU 1%、42 °C |
| 2. Engine Controller | **INTERRUPTED**（啟動與健康檢查成功，30 秒觀察窗被中止） | Controller 工作集 51 MB、日誌僅 10 行（只有 `/health`、`/status`）、啟動時 VRAM 1.6 GB；啟動前置的備份／結構遷移／`--check` 全部成功 |
| 3. Backend | NOT RUN | — |
| 4. Frontend | NOT RUN | — |
| 5. Admin | NOT RUN | — |
| 6. 靜態 HTTP | NOT RUN | — |
| 7. Headless Chromium（`--disable-gpu`） | NOT RUN | 探測器與看門狗已備妥（`cdp_probe.py`），未執行 |
| 8. 首頁／登入頁渲染 | NOT RUN | — |
| 9. Console／Network／資源異常檢查 | NOT RUN | — |

**停止原因**：階段 2 觀察中觸發「模型被 JIT 重新載入」。22:30:26 LM Studio 載入了另一個約 10.7 GB 的模型（與前述 44.5 GB 模型不同），隨後出現連續的 `chat/completions` 請求，狀態為 `GENERATING`，VRAM 升到 13.1 GB、可用 RAM 降到 31.6 GB。這是使用者／外部客戶端的正常使用，**不是 PRINTFILM 載入的**（Controller 啟動時 VRAM 為 1.6 GB，Backend 尚未啟動）。依停止條件，我停止了本輪啟動的 4 個服務（無殘留監聽），沒有碰 LM Studio。可用 RAM 此時仍有 30.8 GB、C: 31.4 GB，另外幾項停止條件都沒被觸發。

**結論**：**沒有**達成 `ZERO_MODEL_HEADLESS_STABILITY_PASS`（階段 3–9 沒跑）。已完成的部分只能說明：在無 PRINTFILM 以外負載時，Windows 閒置基線穩定，Engine Controller 啟動不載入模型、不輪詢。整機當機根因仍**未確認**。

### 13.4 本輪產出（本機，gitignored，不上傳）

`.work/real-machine/diagnostics/freeze-round03/`：`r03b_*.csv`、`r03b_summary.md`、`r03d_gate_observe.csv`、`r03d_stages.csv`、`r03d_logs/`（Controller 等日誌副本）、`cdp_probe.py`、`probe.ps1`、`staged_launch.log`、`monitor.ps1`／`metrics-*.csv`（仍在記錄）。`.work/real-machine/engines/start_engine_uat_comfy_staged.sh` 為帶階段閘門的啟動副本（原腳本未修改）。

## 14. 增補：Round 03 FINAL（2026-12-09 22:19–22:54）

完整驗收矩陣與最終判定見 `docs/FILMPRINT_ROUND_03_FINAL_ACCEPTANCE.md`（最終狀態 `STABILITY_ACCEPTANCE_INCOMPLETE`）。本節只補充對本報告前述結論的修正與新增證據：

- **整份 System 日誌（自 09-17）沒有任何 Kernel-Power 41／6008／BugCheck 1001**；nvlddmkm 僅在 10-15、10-19 出現；WHEA 僅 2 筆已修正錯誤。第 2 節的「72 小時內無硬重啟」可延伸為「日誌保留期內無硬重啟或藍屏紀錄」。
- **`volmgr 45/46` 自 2026-10-23 11:08:57 才開始出現**（此前沒有）。第 4 節「分頁檔只在 E: 導致傾印失敗」仍為 SUSPECTED，但時間點現在有了明確的起點。
- **四次登出**事前 3 分鐘無共同前兆；Security 4647 確認為權限阻塞，原因仍未判定。
- **記憶體壓力的可重現性**：91 筆 `LOW_MEM` 全部發生在 44 GB 模型常駐期間；卸載後 RAM 回到 40+ GB。第 8 節的 SUSPECTED 維持，不升級為 CONFIRMED。
- **使用者表示曾在沒有載入模型時也遇到當機**，因此第 8 節的記憶體假說不能單獨解釋全部症狀；圖形路徑仍是 NOT VERIFIED。
- 外部客戶端（另一個自動化會話）持續觸發 LM Studio JIT，使「零模型」隔離在目前無法維持。
