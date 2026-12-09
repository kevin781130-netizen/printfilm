# PRINTFILM SECURITY KNIFE 01 — Engine Controller 安全加固驗收報告

> ## 更新：Knife 01B 修復後狀態（2026-12-09）
>
> 下方「原始驗收紀錄」是 AGY 在獨立審查**之前**寫的報告，保留作為歷史證據（只把倉庫路徑換成佔位符）。獨立審查（`docs/KNIFE_01_SECURITY_INDEPENDENT_REVIEW.md`）發現了 D-01～D-04 與 R-01，修復與驗證見 `docs/KNIFE_01_SECURITY_REMEDIATION.md`。
>
> 原始紀錄中以下說法**已被取代**：
>
> - 「log_roots 預設繼承 browse_roots」：這正是 D-04。現在 log_roots 絕不退回 browse_roots。未設定時只信任本機設定檔既有的單一日誌檔；明確 `[]` 時完全停用日誌。
> - 「`_do_load` 以 `is_symlink()` 降低 TOCTOU」：這不足以防禦 Junction（D-03）。現在 Windows 以 Handle 鎖定父目錄並驗證最終路徑。
> - 「F-04 PASS」：當時匯入的 H3 Profile 無法套用（D-01），日誌也可寫入模型與執行檔（D-02）。
> - 錯誤碼：Symlink／Junction 統一回報 `REPARSE_POINT_NOT_ALLOWED`；`_do_load` 回報 `INVALID_LOG_FILE_PATH: <原因>`。
>
> | 項目 | 修復後結果 |
> |---|---|
> | D-01 匯入 H3 Profile 可套用（log_file 保留） | VERIFIED |
> | D-02 日誌目標規則 | VERIFIED |
> | D-03 啟動時重新驗證（Windows Handle） | VERIFIED（POSIX 分支 NOT RUN） |
> | D-04 CLI／API 一致 fail closed | VERIFIED |
> | R-01 執行檔／工作目錄／參數信任邊界 | VERIFIED |
> | F-05 受信任 Manifest | VERIFIED（無回歸） |
> | N-01 UNC 路徑不觸發 SMB 連線（複審新發現） | VERIFIED |
> | 測試 | 新增 63 passed；原有安全測試 10 passed；Engine Controller 相關回歸 181 passed、40 skipped（PostgreSQL E2E 本機未執行） |
> | 實機 H3 Runtime 載入／卸載 | NOT RUN（依規範不做真實模型載入；僅以 mock Popen 驗證實機設定流程） |
>
> **修復後狀態**：`SECURITY_REMEDIATION_COMPLETE_PENDING_REAL_MACHINE_ACCEPTANCE`

---

## 原始驗收紀錄（AGY，Knife 01，獨立審查前）

- **日期**：2026-12-09
- **倉庫**：`<REPO>`
- **分支**：`feat/model-library-bootstrap-20261207`
- **Current HEAD**：`48ea5b89de7cb1c766f88bb15eedebad972f649d`（未 Commit、未 Push、未改動 MAIN）
- **審查基準**：Claude 獨立工程審查報告（F-04、F-05）

---

## 總覽

| 項目 | 結果 | 說明 |
|---|---|---|
| **F-04：日誌路徑安全驗證（`log_file`）** | **PASS** | 實作 `resolve_log_file` / `check_log_file` 與 Controller `log_roots`（預設繼承 `browse_roots`，亦可透過 `--log-root` / `log_roots` 明確指定）；拒絕未授權目錄、路徑穿越（`..`）、相對路徑、符號連結目標與父目錄符號連結逃逸、以及不存在的父目錄；保留既有的受信任 H3 `previous.log_file`；`_do_load` 加入縱深防禦檢查。 |
| **F-05：受信任 Manifest 驗證** | **PASS** | Controller 改由全站唯一受信任的 `EngineRegistry`（`controller.engine_registry` → `get_engine_registry()`）依 `(profile.manifest_id, profile.manifest_version)` 解析 Manifest，絕不信任 HTTP 請求提供的任意 Manifest 或 `command_template`；請求附帶 `manifest` 時與受信任註冊版本進行完整比對，拒絕未知 Manifest、偽造 Manifest、竄改 `command_template` / `binding` 與無效版本；未建立第二個 Engine Registry，亦未放寬認證或參數白名單。 |
| **F-04 & F-05 回歸測試** | **PASS** | 新增 `backend/tests/test_engine_controller_security.py` 10/10 通過（隔離 `tmp_path` + mock `subprocess.Popen`，未寫入系統目錄，未執行任意 payload）。 |
| **H3 與既有引擎回歸測試** | **PASS** | `test_unified_engine_architecture.py`（23/23）、`test_engine_controller.py`（1/1）、`test_p2_05_engine_hooks.py` + `test_local_video_provider.py`（27/27）全數通過，既有 H3 路徑匯入、啟動命令、日誌沿用與 GPU Lease 流程無回歸。 |
| **`git diff --check`** | **PASS** | 0 筆空白／格式錯誤。 |
| **實機 GPU 推論重測** | **NOT RUN** | 本次僅針對 Engine Controller 管理驗證層進行安全加固，未改動 H3 模型權重、sd-server 參數語意或 GPU Lease，且依規範不啟動 ComfyUI 開發。 |

---

## 1. F-04 修復摘要（Log File Path Validation）

- **結果**：**PASS**
- **修正內容**：
  1. 在 `backend/app/services/engines/paths.py` 新增 `resolve_log_file()` 與 `check_log_file()`：
     - 拒絕空路徑、控制字元、過長路徑、資料夾尾斜線與相對路徑（`PATH_NOT_ABSOLUTE`）。
     - 顯式拒絕路徑中含 `..` 的路徑穿越（`PATH_TRAVERSAL`）。
     - 顯式拒絕符號連結目標（`SYMLINK_NOT_ALLOWED`）。
     - 驗證父目錄必須已存在且為目錄（`LOG_DIR_MISSING`，不自動建立任意目錄），並對父目錄執行 `resolve(strict=True)` 後確認位於 `AllowedRoots` 內（攔截父目錄 symlink 逃逸，`PATH_OUTSIDE_ROOTS`）。
     - 允許目錄為空時一律 fail closed（`NO_ALLOWED_ROOTS`）。
  2. 在 `backend/app/services/engine_controller.py` 新增 `LocalEngineController.log_roots`（可由 `log_roots` 參數、設定檔 `log_roots` 欄位或 `scripts/local_engine_controller.py --log-root` 明確設定；未指定時繼承 `browse_roots`）；並在 `_do_load()` 開啟日誌前加入縱深防禦（拒絕 symlink 與不存在的父目錄，移除無條件 `mkdir(parents=True)`）。
  3. 在 `backend/app/services/engine_controller_management.py` 的 `validate_components()` 與 `build_spec_dict()` 強制驗證請求提供的 `profile.runtime.log_file`，並將規範化後的真實路徑寫入 `spec["log_file"]`；若請求未填 `log_file`，沿用 Controller 受信任設定檔中的既有 `previous.log_file`（同時防禦性檢查非 symlink 且父目錄存在），保留既有 H3 日誌行為。

---

## 2. F-05 修復摘要（Trusted Manifest Validation）

- **結果**：**PASS**
- **修正內容**：
  1. 在 `backend/app/services/engine_controller.py` 新增 `LocalEngineController.engine_registry` 屬性，預設直接指向唯一的 `get_engine_registry()`（不引入第二個 Engine Registry）。
  2. 在 `backend/app/services/engine_controller_management.py` 以 `_resolve_trusted_manifest(registry, payload)` 取代原本直接反序列化 HTTP `manifest` 的 `_parse_body()`：
     - 依 `profile.manifest_id` 與 `profile.manifest_version` 向本機受信任 `EngineRegistry` 解析受信任 Manifest；找不到或版本不符時 fail closed（400 `MANIFEST_NOT_TRUSTED`）。
     - 若 HTTP 請求同時附帶 `manifest`，將其解析後與本機受信任 Manifest 執行完整結構比對（`supplied.model_dump(mode="json") == trusted.model_dump(mode="json")`）；任何欄位竄改（含新增／修改 `runtime.command_template`、修改 `runtime.kind` 或元件 `binding`）一律拒絕（400 `MANIFEST_TAMPERED`）。
     - 後續 `validate_components()` 與 `build_spec_dict()` 僅使用本機受信任 Manifest，並直接透過 `registry.runtime_for(trusted)` 取得受信任 Driver（移除獨立 `_drivers()` 字典）。
  3. 在 `backend/app/services/engines/manifest.py` 的 `ManifestRuntime` 明確宣告 `command_template` 欄位與控制字元驗證，作為縱深防禦。

---

## 3. 測試結果

| 測試指令 | 結果 | 通過數 |
|---|---|---|
| `pytest backend/tests/test_engine_controller_security.py backend/tests/test_unified_engine_architecture.py backend/tests/test_engine_controller.py -v` | **PASS** | 34 / 34（F-04 6 項、F-05 4 項、統一引擎架構 23 項、Engine Controller 實程序交接 1 項） |
| `pytest backend/tests/test_p2_05_engine_hooks.py backend/tests/test_local_video_provider.py -q` | **PASS** | 27 / 27 |
| `git diff --check` | **PASS** | 0 錯誤 |
| `python -m py_compile ...`（6 個變更／新增檔案） | **PASS** | 6 / 6 |

---

## 4. H3 回歸檢查結果

- **結果**：**PASS**
- 既有 H3（`minimax-h3-fl2va@1.0.0`）透過 `EngineRegistry` 註冊與相容性檢查維持 `compatible=True`。
- 既有 H3 路徑匯入、啟動參數組裝（`--diffusion-model`、`--llm`、`--vae`、`--audio-vae`、`--lora-model-dir`、`--offload-to-cpu`、`--flash-attn off,diffusion=on`）、預設負向提示詞與 24 fps 規則、以及未填 `log_file` 時沿用既有機組日誌位置皆完整保留。

---

## 5. 修改與新增檔案清單

- 修改：`backend/app/services/engines/paths.py`
- 修改：`backend/app/services/engines/manifest.py`
- 修改：`backend/app/services/engine_controller.py`
- 修改：`backend/app/services/engine_controller_management.py`
- 修改：`scripts/local_engine_controller.py`
- 新增：`backend/tests/test_engine_controller_security.py`
- 新增：`docs/KNIFE_01_SECURITY_ACCEPTANCE.md`

---

## 6. 剩餘安全注意事項（Remaining Security Concerns）

1. **未設定 Token 時 `/hook` 與 `/status` 仍放行（既有設計，P2）**：當 `LocalEngineController` 未設定 `--token` / `FILMPRINT_ENGINE_HOOK_TOKEN` 時，管理端點（`/engines`、`/fs/*`）已強制回傳 403 停用，但 `/hook` 與 `/status` 仍無需認證即可呼叫。建議部署時一律強制設定 Token 並僅綁定 loopback（`127.0.0.1`）。
2. **`browse_roots` 內執行檔選擇範圍（P2）**：`executable` 仍以 `AllowedRoots` 限制於允許根目錄內；部署時應避免將泛用系統目錄或含任意直譯器腳本的目錄加入 `browse_roots`。
3. **TOCTOU 窗口（P3）**：日誌檔驗證與實際 `open("ab")` 之間在作業系統層級存在極短時間窗；已在 `_do_load()` 開檔前補上 `is_symlink()` 與父目錄存在檢查以降低風險。

---

## 7. Git 狀態與 HEAD

- **Current HEAD**：`48ea5b89de7cb1c766f88bb15eedebad972f649d`
- **Branch**：`feat/model-library-bootstrap-20261207`
- **Working Tree**：僅包含上述 5 個修改檔與 2 個新增檔（未 Commit、未 Push）。

---

**最終狀態**：`SECURITY_HARDENING_COMPLETE_PENDING_INDEPENDENT_REVIEW`
