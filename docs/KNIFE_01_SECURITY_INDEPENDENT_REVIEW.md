# PRINTFILM SECURITY KNIFE 01 — 獨立安全複審（F-04／F-05）

- 日期：2026-12-09
- 審查者：Claude（獨立複審；未修改任何原始碼、未 Commit、未 Push、未啟動 ComfyUI、未停止任何服務）
- 分支：`feat/model-library-bootstrap-20261207`
- HEAD：`48ea5b89de7cb1c766f88bb15eedebad972f649d`（與預期一致）
- 審查對象：工作目錄中尚未提交的 Security Knife 01 修正（AGY）
- 路徑寫法：本機根目錄以佔位符表示：`<REPO>`（倉庫）、`<H3_MODEL_ROOT>`、`<H3_IMAGE_ROOT>`、`<SCRATCH>`（審查暫存區）

## 最終判定

**`FAIL_WITH_RELEASE_BLOCKERS`**

| 項目 | 判定 |
|---|---|
| F-05 Trusted Manifest | **已修復**（Manifest 確實來自本機 Registry；HTTP 無法注入或竄改）。另有一項既存風險：argv[0]（執行檔）仍由請求指定，見 R-01 |
| F-04 Log File Path | **部分修復**：路徑穿越、根目錄外、junction 逃逸都會被拒絕；但仍可把日誌附加寫入允許根目錄內的**既有模型權重／執行檔／設定檔**（D-02），而且修正造成**已驗證 H3 Profile 套用回歸**（D-01） |
| 阻斷項 | D-01（P1，功能回歸）、D-02（P2，F-04 未達成目的） |

AGY 宣稱的測試結果（34/34、27/27、`git diff --check`）**可獨立重現且屬實**；但這些測試沒有涵蓋 D-01、D-02 的情境。

---

## 1. Git 基準

| 項目 | 結果 |
|---|---|
| Branch | `feat/model-library-bootstrap-20261207` |
| HEAD | `48ea5b8…`，ahead origin 1 |
| 修改 | `engine_controller.py`（+31/−2）、`engine_controller_management.py`（+107/−33）、`engines/manifest.py`（+12）、`engines/paths.py`（+71）、`scripts/local_engine_controller.py`（+12） |
| 未追蹤 | `backend/tests/test_engine_controller_security.py`（438 行）、`docs/KNIFE_01_SECURITY_ACCEPTANCE.md`（AGY 報告） |
| `git diff --check` | PASS（0 筆） |
| 無關修改 | **無**；7 筆都屬於 Security Knife 01 |

本報告新增 `docs/KNIFE_01_SECURITY_INDEPENDENT_REVIEW.md`（本檔），是唯一新增的檔案。

---

## 2. F-04 — Log File Path 逐項檢查

| # | 檢查項目 | 結果 | 證據 |
|---|---|---|---|
| 1 | log_file 受 AllowedRoots 約束 | **部分**：HTTP 路徑（PUT／`/fs/validate`）有；spawn 時沒有（見 #11、D-03） | `paths.py:173-222`；`engine_controller_management.py:145-150` |
| 2 | 父目錄正確解析 | PASS：`parent.resolve(strict=True)` 後檢查 contains | `paths.py:202-206` |
| 3 | `..` 被拒絕 | PASS：`PATH_TRAVERSAL` | `paths.py`（`raw_parts` 檢查）；測試 `test_f04_rejects_path_traversal_and_relative_paths` |
| 4 | 絕對路徑受限 | PASS：非絕對 → `PATH_NOT_ABSOLUTE`；絕對但在根外 → `PATH_OUTSIDE_ROOTS` | 重現 R1 |
| 5 | Symlink 逃逸 | 驗證時 PASS。**真實 symlink 本機無權限建立**，AGY 測試改用 monkeypatch（見 U-01） | 測試第 206 行起 |
| 6 | 父目錄 symlink／junction | 驗證時 PASS：真實 **junction** 逃逸實測被拒（`PATH_OUTSIDE_ROOTS`） | 附錄 R4 |
| 7 | 不存在目錄 fail closed | PASS：`LOG_DIR_MISSING`；已移除 `mkdir(parents=True)` | `paths.py`；`engine_controller.py:453-464` |
| 8 | 空 log_roots fail closed | **部分**：函式層級成立（`NO_ALLOWED_ROOTS`）；但 CLI 傳 `log_roots or None`，空清單會退回 browse_roots（見 D-04） | `scripts/local_engine_controller.py:88-94`；`engine_controller.py:167` |
| 9 | TOCTOU | **未防護**：驗證（PUT）與開檔（load）分離；開檔時只檢查 `is_symlink()` 與 `parent.is_dir()`，junction 不被視為 symlink | 附錄 R4；D-03 |
| 10 | 保留原 H3 日誌設定 | **部分**：PUT 未填 log_file 時沿用 → PASS；但**匯入的 H3 Profile 帶著原日誌路徑**，在預設拓撲下套用失敗 → **FAIL**（D-01） | 附錄 R1 |
| 11 | 其他 API 繞過 | HTTP 端點只有 PUT `/engines/{slot}` 會寫入 spec（經驗證）；`/hook` 只用既有 spec。設定檔載入的 spec 與 spawn 時都**不做根目錄檢查**（信任本機設定檔，屬縱深防禦缺口） | `engine_controller.py:197-210, 453-470`；routes 清單 |

## 3. F-05 — Trusted Manifest 逐項檢查

| # | 檢查項目 | 結果 | 證據 |
|---|---|---|---|
| 1 | Manifest 從本機 Registry 解析 | PASS：`registry.manifest(profile.manifest_id, profile.manifest_version)` | `engine_controller_management.py:56-89` |
| 2 | HTTP 無法注入任意 Manifest | PASS：請求 `manifest` 只做比對，從不使用 | 同上 |
| 3 | 驗證 manifest_id | PASS：找不到 → `MANIFEST_NOT_TRUSTED` | 測試 `test_f05_rejects_unknown_and_forged_manifest` |
| 4 | 驗證 manifest_version | PASS：`manifest_version` 必填（`profile.py:59`），並與 Registry 結果比對 | `engine_controller_management.py` 版本比對 |
| 5 | 拒絕偽造 command_template | PASS：完整 `model_dump` 比對 → `MANIFEST_TAMPERED`（`extra="allow"` 的額外欄位也會納入比對） | 第 81-88 行；測試 `test_f05_rejects_modified_command_template_and_tampered_bindings` |
| 6 | 拒絕偽造 binding | PASS：同上 | 同上 |
| 7 | 拒絕未知 Runtime | PASS：`registry.runtime_for()` → `RUNTIME_DRIVER_REQUIRED` | `build_spec_dict` 第 117 行起 |
| 8 | 拒絕未註冊 Manifest | PASS | 同 #3 |
| 9 | 其他 API 繞過 Registry | PASS：`/fs/validate` 也改用 `_resolve_trusted_manifest`；`/engines` GET、`/fs/list`、`/hook` 不接受 Manifest | 第 191-237 行 |
| 10 | argv 完全來自可信任定義 | **否**：argv[1:] 來自受信任 Manifest、已驗證路徑、enum 選項與不含路徑的 extra_args；但 **argv[0]（執行檔）由請求指定**，只要求位於 browse roots 內且存在（R-01，既存設計） | `engine_controller_management.py:101`；`runtimes.py` `build_command` |
| 11 | 既有 H3 Manifest 相容 | PASS：`minimax-h3-fl2va@1.0.0` 由 Registry 解析，argv 重建一致 | 測試 `test_import_existing_controller_command_preserves_h3_paths`、`test_f05_accepts_trusted_registered_manifest_and_preserves_h3` |

---

## 4. 獨立測試結果

全部在隔離環境執行（`tmp_path`、dummy process、mock `Popen`；未設定 `DATABASE_URL`、不連正式資料庫、不啟動真實引擎）。

| 測試 | AGY 宣稱 | 獨立結果 |
|---|---|---|
| `test_engine_controller_security.py` + `test_unified_engine_architecture.py` + `test_engine_controller.py` | 34/34 | **PASS 34/34**（屬實） |
| `test_p2_05_engine_hooks.py` + `test_local_video_provider.py` | 27/27 | **PASS 27/27**（屬實） |
| `test_media_schema.py` + `test_media_schema_cli.py` + `test_model_settings*.py`（追加） | — | PASS 13/13 |
| `git diff --check` | PASS | **PASS** |
| 真實 H3 推論、真實 Controller load/unload | — | **NOT RUN**（依指示不重跑大型推論、不停止現有服務） |
| 真實 symlink 逃逸 | — | **NOT RUN**：本機沒有建立 symlink 的權限（`UnauthorizedAccessException`）；以 junction 替代實測 |

---

## 5. H3 回歸

| 項目 | 結果 | 說明 |
|---|---|---|
| H3 Manifest | PASS | 未修改；Registry 可正常解析 |
| 原 executable／argv | PASS | 匯入後重建 argv 與原命令一致（單元測試） |
| 原 log_file（spawn 時） | PASS（程式推論） | 既有 spec 的日誌父目錄存在、非 symlink，不會被新的 spawn 檢查擋下。**移除 `mkdir` 後**，若日誌資料夾不存在，load 會回 `INVALID_LOG_FILE_PATH`，不再自動建立 |
| **管理端套用匯入的 H3 Profile** | **FAIL** | D-01 |
| Controller load/unload | NOT RUN（實機）；單元測試 PASS | dummy process 交接測試通過 |
| GPU Lease、Engine Hooks | PASS（單元） | `test_p2_05_engine_hooks.py`、`test_local_video_provider.py` 通過；本次修正沒有改動 `gpu_lease.py`、`engine_hooks.py` |

---

## 6. Findings

### Confirmed Fixed

- **F-05 Manifest 注入**：HTTP 請求不能再提供或修改 Manifest、command_template、binding、runtime kind；只接受本機 Registry 的版本（第 3 節 #1-#9）。
- **F-04 路徑穿越與根外寫入**：`..`、相對路徑、根目錄外、父目錄 junction 逃逸（實測）、不存在的父目錄，都在 PUT／validate 階段被拒絕。
- **F-04 任意建立目錄**：已移除 spawn 時的 `mkdir(parents=True)`。

### Confirmed Defects

#### D-01（P1，阻斷）匯入的 H3 Profile 在預設拓撲下無法套用

- 檔案與行號：`backend/app/services/engines/service.py:144`（匯入時把既有 `log_file` 複製進 Profile）；`backend/app/services/engine_controller_management.py:145-150`（請求帶 log_file 時一律以 log_roots 驗證）；`backend/app/services/engine_controller.py:167`（log_roots 預設等於 browse_roots）；`admin/src/pages/engines/ProfileEditor.tsx:28,137-140`（編輯器保留 `runtime.log_file`，但**沒有可以清除它的欄位**）
- 說明：實機拓撲下，browse roots 是由模型路徑推導出的 `<H3_MODEL_ROOT>`、`<H3_IMAGE_ROOT>`；H3 日誌在 `<REPO>\.work\real-machine\evidence\sd_server_video.log`，位於這兩個根之外。匯入的 Profile 帶著這個日誌路徑，所以 PUT 會被 `PATH_OUTSIDE_ROOTS` 拒絕。單元測試第 124 行起用的是 `log_file=""`，而且設定檔明確給了 `log_roots`，沒有模擬真實拓撲。
- 重現：附錄 R1（讀取 UAT Controller 設定副本、in-process TestClient、`config_path=None`，不寫檔也不 spawn）。
- 證據：`/fs/validate` → `log_file status = PATH_OUTSIDE_ROOTS`；`PUT` → `400 PATH_VALIDATION_FAILED「日誌檔案：日誌路徑不在允許的目錄內」`；同一 Profile 把 log_file 清空 → `200`。
- 影響：先前 UAT 已驗證的「匯入 → 套用 H3 Profile」流程在預設設定下失效，而且管理介面無法自行繞過。
- 建議：任選其一或合併：(a) 請求的 log_file 與 `previous.log_file`（受信任設定檔）相同時，比照沿用規則處理；(b) 匯入時不要把 log_file 帶進 Profile；(c) 預設 log_roots 納入既有 spec 日誌的父目錄。並補一個模擬真實拓撲的測試（沒有 log_roots，匯入的 Profile 帶 log_file）。

#### D-02（P2，阻斷 F-04 驗收）日誌可附加寫入允許根目錄內的既有非日誌檔案

- 檔案與行號：`backend/app/services/engines/paths.py:211-222`（既有檔案只檢查不是資料夾、位於根內）；`backend/app/services/engine_controller.py:167`（log_roots 預設等於模型與執行檔所在的 browse roots）、`:465`（`open("ab")`）
- 說明：`resolve_log_file` 接受根目錄內任何既有一般檔案，沒有副檔名限制，也沒有拒絕 Windows ADS（`name:stream`）。log_roots 預設就是存放模型權重與 Runtime 執行檔的目錄。
- 重現：附錄 R2（只在暫存目錄驗證，未開檔）。
- 證據：`model.gguf`、`sd-server.exe`、`engine_controller_config.json`、`model.gguf:hidden` 都回傳 **ACCEPTED**。
- 影響：持有 Controller Token 的一方（包括透過後端管理 API 操作的管理員），可以讓引擎輸出附加到模型權重、Runtime 執行檔或 Controller 設定檔，造成完整性破壞或服務中斷（DoS）。這仍是 F-04 想防止的「濫用日誌寫入」，只是範圍縮小到允許根目錄內。
- 建議：(1) log_roots 不要預設繼承 browse_roots，改成獨立的專用日誌目錄（未設定時停用自訂 log_file，只沿用設定檔既有值）；(2) 只允許 `.log`／`.txt` 副檔名；(3) 拒絕檔名中的 `:`（ADS）；(4) 既有檔案必須原本就是日誌檔（例如副檔名符合，或由 Controller 先前建立）。

#### D-03（P3，非阻斷）spawn 時沒有重新驗證，存在 TOCTOU

- 檔案與行號：`backend/app/services/engine_controller.py:453-465`
- 說明：開檔前只檢查 `log_path.is_symlink() or not log_path.parent.is_dir()`。Windows junction 的 `is_symlink()` 為 False，而 `open()` 會跟隨 junction；而且這裡沒有根目錄 contains 檢查。PUT 驗證之後，只要在 load 之前把日誌父目錄換成 junction，寫入就會落到根目錄外。從設定檔載入的 spec 也從未經過根目錄驗證。硬連結也無法偵測。
- 重現：附錄 R4，以真實 junction 實測，只評估判斷式，不 spawn。
- 證據：`spawn-time guard blocks junction path: False`；`open('ab') would write to: <SCRATCH>\junction_test\outside\x.log`
- 影響：需要在允許根目錄內具本機寫入權限，才能把日誌導到根外。
- 建議：在 `_do_load` 呼叫同一個 `resolve_log_file(self.log_roots, spec.log_file)`，以結果開檔；可行的話用 `os.open` 搭配 `O_NOFOLLOW`，或開檔後以 `GetFinalPathNameByHandle`／`os.path.realpath(fd)` 再確認一次。

#### D-04（P3，非阻斷）「空 log_roots fail closed」只在函式層級成立

- 檔案與行號：`scripts/local_engine_controller.py:88-94`；`backend/app/services/engine_controller.py:167`
- 說明：CLI 傳入 `log_roots or None`，沒有設定時退回 browse_roots。AGY 報告中「允許目錄為空時一律 fail closed」對實際部署不成立。
- 重現：附錄 R3。
- 建議：修正文件描述，或依 D-02 建議改成沒有專用日誌目錄就停用自訂 log_file。

### Remaining Security Risks

- **R-01（P2，既存，不在本次修正範圍）argv[0] 沒有綁定到受信任 Manifest**：`engine_controller_management.py:101` 只要求執行檔位於 browse roots 內且存在。`<H3_IMAGE_ROOT>` 內就有 Python 直譯器（`py312\python.exe`）等非預期的執行檔。依審查規則，**沒有執行任意命令做驗證**，可利用性 NOT VERIFIED。建議：Manifest 宣告允許的執行檔名稱（或 SHA256 pin），Controller 依此比對。
- **R-02（P3）`FILMPRINT_ENGINE_MANIFEST_DIRS` 的信任邊界**：`manifest.py:222-229` 會從額外目錄載入「受信任」Manifest，而 `command_template`（這次正式寫進 schema，`runtimes.py:133-157` 會使用）可以決定 argv。安全性取決於這些目錄的 ACL，需在部署文件註明只能指向管理員才可寫入的位置。
- **R-03（P3）`registry.manifest()` 不排除 `test_only`**：`registry.py:73-81`。目前內建 Manifest 都不是 test_only，風險低；建議正式解析時排除。

### Unverified Behavior

- **U-01** 真實 symlink 逃逸：本機沒有 symlink 權限，AGY 測試在這種情況下改用 monkeypatch。已用 junction 實測替代（驗證階段 PASS、spawn 階段見 D-03）。在開發者模式或管理員權限下 → **NOT VERIFIED**。
- **U-02** 真實 Controller load/unload 與 H3 推論：依指示不重跑 → **NOT RUN**。移除 `mkdir` 對日誌資料夾不存在時的影響，只做程式推論。
- **U-03** R-01 的實際可利用性 → **NOT VERIFIED**（規則禁止執行任意命令）。

### Non-blocking Improvements

- `resolve_log_file` 的符號連結檢查在 `candidate.is_symlink()` 與 `target.is_symlink()` 重複執行，可以合併。
- 建議把附錄 R1-R4 的情境轉成正式測試（真實拓撲匯入、既有權重檔、ADS、junction）。
- `docs/KNIFE_01_SECURITY_ACCEPTANCE.md` 對 F-04「PASS」與「空 log_roots fail closed」的描述需要依本報告更正。

---

## 7. 附錄：重現方式（全部唯讀或只用暫存目錄）

腳本：`<SCRATCH>\sec_repro.py`（不在倉庫內）。在 `backend/` 下以 `PYTHONPATH=.` 執行，參數是 UAT Controller 設定**副本**。執行前後該副本的 SHA256 不變，`git status` 也不變。

- **R1** 載入 UAT 設定副本 → `LocalEngineController(config_path=None)` → 用 `service._match_manifest`／`_profile_from_command` 匯入 H3 Profile → TestClient（不進入 lifespan）`POST /fs/validate`、`PUT /engines/local-video`。
  - 結果：browse/log roots＝`<H3_MODEL_ROOT>`、`<H3_IMAGE_ROOT>`；validate 回 `PATH_OUTSIDE_ROOTS`；PUT 回 400；log_file 清空後回 200（`persisted=False`）。
- **R2** 暫存目錄內建立 `model.gguf`、`sd-server.exe`、`engine_controller_config.json`，對它們與 `model.gguf:hidden` 呼叫 `resolve_log_file`（不開檔）。
  - 結果：全部 ACCEPTED。
- **R3** `LocalEngineController(log_roots=[])` 得到 0 個根（fail closed）；CLI 的 `log_roots or None` 則退回 browse_roots。
- **R4** 在 `<SCRATCH>\junction_test` 以 `mklink /J root\j → outside` 建立 junction（symlink 因權限不足無法建立）。
  - `resolve_log_file(root, root\j\x.log)` → `PATH_OUTSIDE_ROOTS`（驗證階段正確）。
  - 同一路徑代入 spawn 判斷式 → 不阻擋，`open('ab')` 會寫到 `outside\x.log`。
  - 測試完畢已刪除 junction 與暫存目錄。

`CLAUDE_SECURITY_KNIFE_01_REVIEW_COMPLETE`
