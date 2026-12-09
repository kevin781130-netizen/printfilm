# PRINTFILM SECURITY KNIFE 01B — Engine Controller 安全審查缺陷修復報告

- **日期**：2026-12-09
- **倉庫**：`<REPO>`（本機路徑一律以佔位符表示）
- **分支**：`feat/model-library-bootstrap-20261207`
- **基準 Commit**：`48ea5b89de7cb1c766f88bb15eedebad972f649d`（Unified AI Engine，已推送，保持不變）
- **審查來源**：`docs/KNIFE_01_SECURITY_INDEPENDENT_REVIEW.md`（原始報告保留不改，作為歷史證據）
- **範圍**：D-01、D-02、D-03、D-04、R-01 修復，F-05 回歸；另封閉複審時發現的 UNC／SMB 連線問題（N-01）

---

## A. 結果矩陣

| 項目 | 原嚴重度 | 結果 | 依據 |
|---|---|---|---|
| D-01 匯入的 H3 Profile 套用失敗（400 PATH_OUTSIDE_ROOTS） | P1 | **VERIFIED** | 測試 4 項 + 實機 UAT 設定流程檢查（Import → Validate → PUT 200 → Apply，log_file 未清空、未改寫） |
| D-02 日誌可附加寫入模型／執行檔／設定檔／ADS | P2 | **VERIFIED** | 測試 29 項（含真實 Symlink、真實 Junction、UNC 不觸碰檔案系統） |
| D-03 啟動時未重新驗證（TOCTOU） | P3 | **VERIFIED（Windows）** | 測試 5 項，真實 Junction 替換父目錄與祖先目錄；POSIX 分支 **NOT RUN** |
| D-04 CLI `log_roots or None` 隱式退回 | P3 | **VERIFIED** | 測試 5 項，經真實 argparse 流程（`build_parser` + `build_controller`）與 API 比對 |
| R-01 argv[0] 由請求決定 | P2 | **VERIFIED** | 測試 14 項（Popen 全部 mock） |
| F-05 受信任 Manifest | — | **VERIFIED（無回歸）** | 測試 6 項 + AGY 原有 4 項 |
| N-01 請求指定 UNC 路徑觸發 SMB 連線（複審新發現） | P2 | **VERIFIED** | 測試 3 項，以檔案系統呼叫記錄器證明 0 次觸碰；關閉防護的突變測試確認記錄器有效 |
| 實機 H3 Runtime 載入／卸載 | — | **NOT RUN** | 依規範不做真實模型載入或推論；只用 mock Popen 跑過實機設定的 `_do_load` |

---

## B. 修復內容與理由

### D-01 / D-04：日誌信任邊界與 browse_roots 分離

- `validate_log_roots()` 有三種模式：**unset**（未設定，None）、**disabled**（明確 `[]`）、**configured**（清單）。非清單、相對路徑、`..`、不存在、Reparse Point 或系統資料夾一律在啟動時報錯（CLI 會以參數錯誤結束）。
- log_roots **絕不**退回 browse_roots 或模型目錄。
- **unset 模式**：Controller 啟動時從本機設定檔記下「既有的單一日誌檔」（`_capture_trusted_legacy_entries`，不經 HTTP）。只信任這一個檔案，不信任整個資料夾，因此實機 H3 的 `sd_server_video.log` 免設定就能繼續使用，使用者也不需要清空 log_file。
- **disabled 模式**：不允許任何日誌。
- CLI 抽出 `build_parser()` / `build_controller()`，測試使用與實機相同的初始化流程。

### D-02：日誌目標檔案規則

- 只允許 `.log`、`.txt`（實機 H3 日誌為 `.log`）。
- 一律拒絕：
  - ADS（`:stream`、`::$DATA`）
  - 相對路徑、`..`
  - 保留裝置名稱
  - 資料夾
  - 父目錄不存在
  - 目標或父層為 Symlink／Junction／Reparse Point
  - 既有二進位檔頭（GGUF／PE／ZIP／ELF／pickle）
  - 受保護檔案（設定檔與 `.bak`／`.tmp`、執行檔、模型元件）
- 修正 `is_reparse_point()`：原實作用 ctypes 預設 `c_int`，把不存在路徑的 `-1` 誤判為 Reparse Point，導致所有新日誌都被拒絕。改為 `os.lstat` + `st_file_attributes`。

### D-03：啟動時重新驗證（Windows Handle 驗證）

`_do_load()` 每次啟動都重新呼叫 `open_safe_log_file()`。Windows 流程如下：

1. 先以 `FILE_LIST_DIRECTORY | FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT` 開啟父目錄，並且不給 `FILE_SHARE_DELETE`。
   - 實測這個 Handle 會阻止父目錄被改名或刪除，也會阻止祖先目錄被改名。
2. 透過 Handle 確認：
   - 不是 Reparse Point；
   - `GetFinalPathNameByHandleW` 結果等於驗證時的路徑；
   - 位於 log_roots 內，或等於受信任的既有日誌。
3. 以上通過後，才以 `OPEN_ALWAYS | FILE_FLAG_OPEN_REPARSE_POINT` 建立或開啟日誌檔，再用 Handle 確認：
   - 不是資料夾、不是 Reparse Point；
   - 硬連結數 ≤ 1；
   - 最終路徑正確。
4. 結果：驗證失敗時**不會**在允許範圍外留下空檔案（測試已驗證），回傳 `500 INVALID_LOG_FILE_PATH: <原因>`，且不呼叫 Popen。

### R-01：執行檔、工作目錄與參數的信任邊界

完整追蹤：API Request → `_resolve_trusted_manifest` → Profile → Registry Driver → `build_spec_dict` → `_do_load` → Popen。

- **執行檔**：
  - 檔名必須在 Driver 白名單內（`sd-server.exe`／`sd-server`），或在受信任 Manifest 的 `runtime.allowed_executables` 內。
  - 直譯器／Shell 一律拒絕。
  - 沒有白名單時回傳 `EXECUTABLE_ALLOWLIST_EMPTY`。
  - 位於 browse_roots 內**不代表**可信任。
  - argv[0] 改為驗證後的真實路徑。
- **工作目錄**：只能是已驗證執行檔所在的資料夾（`WORKING_DIR_NOT_TRUSTED`），避免從請求指定的目錄載入 DLL。
- **extra_args**：只能使用受信任 Manifest `runtime.allowed_extra_args` 宣告的旗標，預設為空，也就是不允許任何旗標。值不可含 `:`，也不可像檔名（`EXTRA_ARG_NOT_ALLOWED`）。
- **自由文字選項**（`type: string`，例如 H3 的 `max_vram`）：值不可以 `-` 開頭、不可含 `:`、不可像檔名（`OPTION_VALUE_NOT_ALLOWED`）。
- 本機設定檔既有的執行檔維持受信任，所以實機 H3 的 argv 套用前後完全相同。

### N-01：UNC／裝置路徑在任何檔案系統存取前即拒絕（複審新發現）

- **問題**：`resolve_log_file`（`lstat`）、`AllowedRoots.resolve`（`resolve`）、`check_executable`（受信任比對時的 `resolve`）、`_norm_path_set`（`resolve`）原本會對請求提供的 `\\host\share\...` 先做檔案系統呼叫。Windows 因此會主動連線到該 SMB 主機，可能外洩 Controller 帳號的 NTLM 憑證。
- **修復**：新增 `_reject_untrusted_network_path()`，在上述呼叫之前以純字串比對擋下 UNC／裝置路徑。只有字面上位於已設定的 UNC 允許目錄內，或等於本機設定檔既有路徑時才放行。

### F-05：保留

- Manifest 只從本機 `EngineRegistry` 依 `(manifest_id, manifest_version)` 解析。
- 請求中的 `manifest` 可省略；若有提供，必須與註冊版本完全相同，否則回傳 `MANIFEST_TAMPERED`。
- 未知、`test_only` 或版本不符的 Manifest 回傳 `MANIFEST_NOT_TRUSTED`。
- 沒有建立第二個 Registry、Controller 或 Scheduler。

---

## C. API 行為變更

- 只有日誌路徑不合格時，`PUT` 仍回傳既有錯誤碼 `PATH_VALIDATION_FAILED`，另以 `detail.reason` 附上具體原因（例如 `NO_ALLOWED_ROOTS`、`LOG_EXTENSION_NOT_ALLOWED`）。
- 新錯誤碼：
  - `MANIFEST_NOT_TRUSTED`、`MANIFEST_TAMPERED`
  - `EXECUTABLE_NOT_ALLOWED`、`EXECUTABLE_FORBIDDEN`、`EXECUTABLE_ALLOWLIST_EMPTY`
  - `WORKING_DIR_NOT_TRUSTED`
  - `EXTRA_ARG_NOT_ALLOWED`、`OPTION_VALUE_NOT_ALLOWED`
- `_do_load` 日誌錯誤改為 `INVALID_LOG_FILE_PATH: <原因>`。
- **相容性注意**：已儲存且帶有 `extra_args` 的 Profile，在 Manifest 宣告 `allowed_extra_args` 之前會被拒絕。實機 H3 Profile 的 `extra_args` 為空，不受影響。
- 協定文件已同步更新：`docs/ENGINE_CONTROLLER_PROTOCOL.md` 第 6 節。

---

## D. 修改檔案

| 檔案 | 內容 |
|---|---|
| `backend/app/services/engines/paths.py` | 日誌規則、Reparse 判定修正、Windows Handle 安全開檔、執行檔白名單檢查、UNC 前置拒絕 |
| `backend/app/services/engine_controller.py` | log_roots 模式、受信任既有項目、受保護檔案清單、`_do_load` 重新驗證 |
| `backend/app/services/engine_controller_management.py` | 受信任 Manifest、執行檔／工作目錄／參數／選項檢查、日誌錯誤 `reason` |
| `backend/app/services/engines/manifest.py` | `allowed_executables`、`allowed_extra_args`、`command_template` 驗證 |
| `backend/app/services/engines/runtimes.py` | Driver 執行檔與旗標白名單 |
| `scripts/local_engine_controller.py` | `--log-root`、`build_parser`／`build_controller`、設定錯誤 fail closed |
| `backend/tests/test_engine_controller_security.py` | AGY 原有 10 項；3 處斷言更新為新的具體錯誤碼 |
| `backend/tests/test_engine_controller_security_remediation.py` | 新增 63 項 |
| `docs/ENGINE_CONTROLLER_PROTOCOL.md` | 第 6 節依實際 API 更新 |
| `docs/KNIFE_01_SECURITY_ACCEPTANCE.md` | 頂部加入修復後狀態；原始驗收內容保留為歷史紀錄 |
| `docs/KNIFE_01_SECURITY_REMEDIATION.md` | 本文件 |
| `docs/KNIFE_01_SECURITY_INDEPENDENT_REVIEW.md` | 原始獨立審查報告，未修改 |

---

## E. 驗證指令與結果

以下皆在 `backend/` 下執行（`DATABASE_URL` 未設定，`pytest -q -p no:cacheprovider`）。

| 順序 | 指令 | 結果 |
|---|---|---|
| 1 | `pytest tests/test_engine_controller_security_remediation.py` | **63 passed**，0 skipped |
| 2 | `pytest tests/test_engine_controller_security.py` | **10 passed** |
| 3 | Engine Controller 相關回歸：`test_unified_engine_architecture`、`test_engine_controller`、`test_p2_05_engine_hooks`、`test_local_video_provider`、`test_ark_localai_image_dispatch`、`test_gpu_lease`、`test_p2_01b_c_final_blockers`、`test_p2_01b_recovery_closure`、`test_uni06_mcp_server`、`test_uni08_production_dispatch`、`test_uni09_production_recovery`、`test_video_task_lifecycle_gpu_lease`、`test_media_schema`、`test_media_schema_cli`、`test_model_settings*` | **181 passed，40 skipped**（skip 原因：`E2E_DATABASE_URL` 未設定，PostgreSQL 情境本機未執行；不視為通過） |
| 4 | `git diff --check` | 無錯誤 |
| 5 | `python -W error::SyntaxWarning -m py_compile`（8 個檔案）＋ import（含 `app.main` 與 CLI） | 通過 |
| 6 | 實機 UAT 設定 H3 流程檢查（暫存腳本，不提交）：Import → `/fs/validate` → PUT → Apply → `_do_load`（mock Popen） | Validate 全部 OK；PUT 200；log_file、argv、cwd 保留；啟動走 D-03 Handle 驗證開檔成功；證據日誌大小與 mtime 不變，設定檔不變 |

### Windows 專屬結果

| 檢查 | 結果 |
|---|---|
| 真實 NTFS Junction（`_winapi.CreateJunction`） | 已建立並測試：父目錄逃逸、目標偽裝 `.log`、log root 本身為 Junction、驗證後替換父目錄、驗證後替換祖先目錄、`_do_load` 前替換 |
| 真實 Symlink | 本機已可建立（獨立審查時的 U-01 為 NOT RUN），本次實際執行並通過 |
| 硬連結 | 實際建立並驗證被拒（`HARDLINK_NOT_ALLOWED`） |
| POSIX `O_NOFOLLOW` 分支 | **NOT RUN**（本機為 Windows） |

---

## F. 剩餘風險

| # | 風險 | 等級 | 說明／建議 |
|---|---|---|---|
| 1 | 實機 H3 Runtime 尚未以新程式碼真實載入／卸載 | 待驗收 | 依規範本次不做；下次實機驗收時跑一次 load／unload，確認日誌持續寫入原檔 |
| 2 | 允許目錄內被改名為白名單檔名的任意程式 | P3 | 檔名白名單無法辨識內容；建議後續以 SHA-256 釘選受信任執行檔 |
| 3 | R-02：`FILMPRINT_ENGINE_MANIFEST_DIRS` 的信任邊界 | P3 | 本次未改；Manifest 目錄須設為只有管理者可寫 |
| 4 | R-03：`registry.manifest()` 本身不排除 `test_only` | P3 | Controller 管理 API 已拒絕；其他呼叫端未改 |
| 5 | `/hook`、`/status` 在沒有 Token 時仍開放 | P3（既有設計） | 部署時務必設定 Token，並只綁定 127.0.0.1 |
| 6 | Windows 父目錄 Handle 鎖定期間 | 低 | 只在開檔瞬間持有，日誌開啟後即釋放 |
| 7 | `paths.py` 超過 500 行 | 維護性 | 後續可把日誌規則與 Windows 開檔拆成獨立模組 |
| 8 | 既有文件 `docs/UNIVERSAL_DIRECTOR_MODEL_PACKS.md` 含本機模型路徑 | 隱私 | 非本次範圍，未修改；建議另行脫敏 |

**沒有未封閉的 Release Blocker。** 唯一未完成的是實機 H3 載入／卸載驗收（第 1 項）。
