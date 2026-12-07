# FILMPRINT FIX 05 最終實機驗收（PostgreSQL 16 恢復 + 完整回歸 + WebM 下載修正）

- 日期：2026-12-08
- 分支：`feat/model-library-bootstrap-20261207`
- HEAD：`ad1f17375cfb71ad3e0ec1541f635cdb4ec8cc4b`（未變動；未 Commit、未 Push）
- 機器：Windows 11 Pro 26300、RTX 5090、Chrome 158
- 證據目錄（Git 忽略）：`.work/real-machine/evidence/fix05-pg/`

## 最終狀態：`FIX05_FINAL_PASS`

PostgreSQL 16 情境已實際執行（不再 skip），FIX 05 契約、FIX 01/02/04、UNI-08/09/10（SQLite + PG16）、CI 後端清單、前端測試／型別檢查／建置與 Chrome 播放全部通過。
剩餘失敗皆已在未修改基準（HEAD 乾淨 worktree，同一 PG16）上逐一比對節點 ID 完全相同，屬既有基準失敗。

## 1. 環境

| 項目 | 結果 |
|---|---|
| PostgreSQL | 16.16（EDB 官方安裝程式 `postgresql-16.16-3-windows-x64.exe`，winget 驗證 SHA256 後安裝；僅 Server + Command Line Tools，未裝 pgAdmin／StackBuilder） |
| Service | `postgresql-x64-16`，Running，Automatic |
| Port | 5432 |
| 暴露範圍 | `listen_addresses = 'localhost'`，僅監聽 `127.0.0.1` / `::1`；`pg_hba` 僅 local + 127.0.0.1/32 + ::1/128，`scram-sha-256` |
| 超級使用者密碼 | 隨機 32 字元，存於 Repository 外、僅目前 Windows 使用者可讀的目錄；安裝用選項檔已刪除 |
| 測試角色 | `printfilm_uat`：LOGIN，NOSUPERUSER／NOCREATEDB／NOCREATEROLE／NOREPLICATION／NOBYPASSRLS |
| 測試資料庫 | `printfilm_uat`（E2E）、`printfilm_uat_test`（`db_session` fixture 派生），兩者 owner 皆為 `printfilm_uat`，已 REVOKE PUBLIC 的 CONNECT／TEMPORARY |
| 連線設定 | 僅經工作階段環境變數（`DATABASE_URL`、`E2E_DATABASE_URL`、`REQUIRE_E2E_INFRA=1`、`SECRET_KEY` 同 CI），由 Repository 外的載入腳本設定；未建立或覆蓋 `.env`；密碼未出現在任何 tracked 檔或證據日誌（已掃描） |
| 確認為 PG16 | `SELECT current_database(), current_user, version()` → `printfilm_uat | printfilm_uat | PostgreSQL 16.16`；UNI 測試 fixture 斷言 `engine.dialect.name == "postgresql"` |

## 2. 修改檔案

### FIX 01–05 既有修改（保留，未再改動）

| 檔案 | 內容 |
|---|---|
| `backend/app/services/studio_tools.py` | FIX 01/04/05：以完整 task_id 的 SHA-256 命名、ownership sidecar 驗證、依實際內容決定 `.webm`／`.mp4`（無法辨識 → `.bin`） |
| `backend/app/services/local_video_provider.py` | FIX 02：sd-server `generating` → running、`result.b64_json` 解析與驗證 |
| `backend/app/services/ark.py` | FIX 02/05：`data:` URI 下載驗證；本地影片分鏡路徑先正規化容器再 QC |
| `backend/app/services/storage.py` | FIX 05：`detect_video_container`／`normalize_video_container`（VP8/VP9/AV1 + PCM Matroska → WebM + Opus） |
| `backend/tests/test_studio_tools_video_filename.py`、`test_sdcpp_video_real_contract.py`、`test_studio_tools_video_ownership.py`、`test_video_container_mime.py` | FIX 01/02/04/05 測試 |

### 本次新增修改

| 檔案 | 內容 |
|---|---|
| `frontend/src/lib/clientDownload.ts` | 新增 `videoDownloadExtension(blob, fallback='mp4')`：依 Blob MIME（即 HTTP Content-Type，忽略 `codecs` 參數）回傳 `webm`／`mp4`，其他或未知沿用既有 `mp4`。`downloadSingleVideo` 與 `zipVideosClient` 改用之，檔名清理與重名去重規則不變 |
| `frontend/src/pages/GenerationPage.tsx` | 影片下載副檔名改用 `videoDownloadExtension(blob)`；音訊 `mp3`、圖片 `png` 不變 |
| `frontend/src/pages/GenerationTasksPage.tsx` | 同上；文字 `txt` 等其他類型不變 |
| `frontend/tests/client-download.test.mjs`（新） | 6 項：WebM、MP4、未知 MIME 回退、單片下載依 Content-Type 而非 URL、打包下載逐檔判定與去重、一般檔案下載不受影響 |
| `docs/FILMPRINT_FIX05_FINAL_ACCEPTANCE.md`（本文件，新） | 驗收摘要 |

未修改 `package-lock.json`、CI workflow、任何 skip 條件、QC 門檻或雲端 Provider。

## 3. 測試矩陣

| 測試範圍 | PASS | FAIL | SKIP | 結論 |
|---|---:|---:|---:|---|
| FIX 05（`test_video_container_mime.py`） | 30 | 0 | 0 | PASS |
| FIX 01/02/04（3 個檔案） | 45 | 0 | 0 | PASS |
| UNI-08（SQLite 17 + PG16 17） | 34 | 0 | 0 | PASS |
| UNI-09（SQLite 23 + PG16 23 + 1 不分方言） | 47 | 0 | 0 | PASS |
| UNI-10（SQLite 2 + PG16 2） | 4 | 0 | 0 | PASS |
| Backend CI（workflow 實際 37 檔清單，PG16，`REQUIRE_E2E_INFRA=1`） | 477 | 0 | 1 | PASS（skip 為需操作員啟用的 LM Studio live 測試，CI 上同樣 skip） |
| 先前依賴集合（含 storage／studio_tools／分鏡路徑，PG16） | 546 | 10 | 0 | 10 項皆為既有基準失敗（見 §4）；已於後續收斂修復，現為 560 passed／0 failed（見 §6） |
| Frontend `npm test` | 394 | 0 | 0 | PASS（含新增 6 項） |
| Frontend `npx tsc -b` | exit 0 | | | PASS |
| Frontend `npm run build` | exit 0 | | | PASS |
| Chrome Playback（3 個 URL） | 3 | 0 | 0 | PASS |

UNI-08/09/10 總計 85 passed、0 skipped；先前報告的 42 個 PostgreSQL skip 已全部實際於 PG16 執行並通過。執行後檢查 `printfilm_uat` 庫中無 `uni08-/09-/10-` 測試使用者殘留、`task_runs` 為 0。

### Chrome 驗證（真實 FastAPI app + PG16 + `/static` StaticFiles）

下載檔名由 Vite 直接載入的未打包 `clientDownload.ts` 產生，攔截 `<a>.click()` 記錄檔名，未寫入任何下載檔。

| URL | Content-Type | 實際 bytes | 播放 | 音訊解碼 | 下載檔名 |
|---|---|---|---|---|---|
| 新 `v_604a…0d68.webm`（RTX 5090 真實輸出 remux） | `video/webm` | EBML | 832×480，1.632 s，39 幀，0 掉幀，播完 | 28,060 bytes | `…_p1.webm` |
| 新 `v_550f…7d28.mp4` | `video/mp4` | `ftypisom` | 320×180，2 s，48 幀，0 掉幀，播完 | 無音軌（合成測試片） | `…_p1.mp4` |
| 舊 `v_3_00000000.mp4`（FIX 03 原始，未動） | `video/mp4` | EBML | 832×480，1.583 s，39 幀，0 掉幀，播完 | 208,000 bytes | `…_p1.mp4` |

`canPlayType('video/webm; codecs="vp8, opus"')` = `probably`。

## 4. 項目狀態

| 狀態 | 項目 |
|---|---|
| PASS | PG16 安裝與僅本機暴露；UNI-08/09/10 PG 情境；FIX 05 契約（副檔名、Content-Type、SHA-256 ownership、舊 URL、舊錯誤副檔名不重用、QC 拒絕損毀檔、uni09/uni10 重試契約）；FIX 01/02/04；CI 後端清單；前端測試／型別／建置；WebM 下載副檔名；Chrome 播放 |
| EXISTING_BASELINE_FAILURE（已於 §6 收斂修復） | `test_asset_media_metadata` ×5、`test_tts_tokenfree_fallback::test_explicit_tts_model_does_not_fallback_to_another_model_or_edge`、`test_printfilm_studio_defaults_audio`（kimi-k2.6）、`test_kepu_shot_edit_demote::test_narration_edit_invalidates_continuous_audio`、`test_team_content` ×2。後 3 項先前因 PG 連線拒絕而 ERROR，本次 PG 恢復後實際執行即失敗；已在 HEAD 乾淨 worktree + 同一 PG16 上重跑，失敗節點 ID 逐一相同（`baseline_failed_ids.txt` 與 `current_failed_ids.txt` diff 無差異），與 FIX 01–05 無關，未擴大修復 |
| NOT_RUN | Safari／iOS 播放（本機無 macOS／iOS 裝置）；完整 2 小時全量測試（依指示不執行） |
| BLOCKED | 無 |

### 已知限制（未變更，供審查）

- 舊 URL `v_3_00000000.mp4` 內容其實是 Matroska，但為保留舊 URL 與檔案不變，伺服器仍回 `video/mp4`。前端依 Content-Type 決定副檔名，所以此舊檔下載仍為 `.mp4`。新任務一律輸出正確名稱。
- Remux 後時長由 1.583 s 變為 1.632 s（Opus 補幀），影像幀逐幀相同。
- 引擎若改設定直接輸出 Opus 或無音訊，可省去 remux。

## 5. Git 收尾（FIX 05 驗收當時）

- `git diff --check`：無空白錯誤
- Tracked 修改 7 檔，Untracked 6 檔（5 個測試 + 本文件），皆保留未提交
- 未 Commit、未 Push、未切換分支、未 stash／reset／clean、未修改 MAIN
- 驗證用的 HEAD worktree 位於 scratchpad，已移除；未刪除任何既有影片、模型或 Artifact

## 6. 後續收斂（2026-12-08）

- 上表 10 項既有基準失敗已完成根因審計與修復：1 項產品缺陷（科普內建口播改旁白後仍沿用舊影片，修正於 `backend/app/api/projects.py`）、9 項過時測試／Fixture。詳見 [FILMPRINT_POST_FIX_AUDIT_REPAIR.md](./FILMPRINT_POST_FIX_AUDIT_REPAIR.md)。
- 修復後於 PG16 `printfilm_uat_test`：原十項 10 passed；原依賴集合 560 passed／0 failed；Backend CI 37 檔 477 passed／1 既有 skip；Frontend 394 passed、`tsc -b`／build 通過。
- FIX 01–05 與上述修復已整合為單一 Commit 推送至 `feat/model-library-bootstrap-20261207`（未修改 main），Commit SHA 與 CI 結果記錄於收斂文件 §8。
