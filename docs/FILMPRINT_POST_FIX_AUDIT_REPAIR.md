# FILMPRINT_POST_FIX_AUDIT_REPAIR — 十項既有失敗修復與 FIX 01–05 整合收斂

- 日期：2026-12-08
- 分支：`feat/model-library-bootstrap-20261207`（基準 HEAD `ad1f17375cfb71ad3e0ec1541f635cdb4ec8cc4b`）
- 範圍：FIX 01–05 實機修復整合提交 + 根因審計確認的 10 項測試失敗（1 項產品缺陷、9 項過時測試／Fixture）
- 證據（Git 忽略）：`.work/real-machine/evidence/final-repair/`、`fix05-pg/`、`fix03/`
- Commit SHA 與 GitHub Actions 結果：見文末 §8（推送後補記）

## 1. 十項失敗根因與修復

| # | 測試 | 分類 | 根因 | 修改檔案 | 修復方式 | 結果 |
|---|---|---|---|---|---|---|
| 1–4 | `test_asset_media_metadata.py`：`test_upload_endpoint_replaces_metadata_and_archives_previous`、`test_editing_next_generation_freezes_legacy_media_options`、`test_media_replacement_cannot_keep_previous_model[True/False]` | TEST_FIXTURE_BUG | `7efc101` 讓回應經 `asset_reference_view` 再做專案授權；測試只 mock `get_owned_asset` 且以 `AsyncMock()` 當 DB | `backend/tests/test_asset_media_metadata.py` | 不再 mock 授權：假 DB 依編號回傳資產列與具 `user_id` 的專案列，真實 `get_owned_asset → get_owned_drama_project → require_drama_project_access` 全程執行；以 spy 保留原呼叫次數斷言。新增非擁有者（update／upload）回 404 且未 commit、資料不變的反向測試 | PASS |
| 5 | `test_asset_media_metadata.py::test_tts_records_successful_fallback_model` | TEST_FIXTURE_BUG | `3a88eb2` 後 `_resolved_audio_model(model_id=None)` 收參數，舊 lambda 不收 | 同上 | lambda 符合現行簽名；新增斷言實際嘗試順序 `first → fallback` | PASS |
| 6 | `test_tts_tokenfree_fallback.py::test_explicit_tts_model_does_not_fallback_to_another_model_or_edge` | TEST_CONTRACT_OUTDATED | 測試以繁體「所選語音模型」比對，產品依倉庫規範輸出簡體；後續保護斷言從未執行 | `backend/tests/test_tts_tokenfree_fallback.py` | 比對完整簡體訊息「所选语音模型 logical-tts-id 生成失败；已停止自动切换其他模型」；上游僅呼叫一次、未退回 edge-tts 的斷言現已實際執行 | PASS |
| 7 | `test_printfilm_studio_defaults_audio.py::test_workflow_replaces_retired_models_without_changing_saved_nodes` | TEST_CONTRACT_OUTDATED | `8be065d` 起文字模型依供應商中立契約原樣保留 | `backend/tests/test_printfilm_studio_defaults_audio.py` | `kimi-k2.6`、`gpt-5.5` 預期改為原樣；其餘三筆（`gpt-6-astra`、`gpt-image-2→2.5`、`seedream-5.0-pro→5.0`）不變 | PASS |
| 8 | `test_kepu_shot_edit_demote.py::test_narration_edit_invalidates_continuous_audio` | **PRODUCT_BUG** | Seedance 內建口播（科普 full 預設）下只改旁白：舊影片（含舊口播）保留、`project_audio_ready()` 回報就緒，專案退回 `VIDEO_READY`，成片仍念舊旁白 | `backend/app/api/projects.py`、`backend/tests/test_kepu_shot_edit_demote.py` | 見 §2 | PASS |
| 9 | `test_team_content.py::test_team_content_create_requires_real_source` | TEST_CONTRACT_OUTDATED | `efbafa9` 已退役獨立團隊；測試手動掛載正式 App 未掛載的團隊 router | `backend/tests/test_team_content.py` | 改為 `test_team_content_create_is_retired_in_production_app`：以正式 `app.main.app` 路由驗證 `POST /api/teams/{id}/projects` 與帶 `team_id` 的 `POST /api/drama/projects` 皆 410，且無專案／任務寫入 | PASS |
| 10 | `test_team_content.py::test_team_content_transfer_refuses_busy_then_preserves_id_and_old_costs` | TEST_CONTRACT_OUTDATED | 同上 | 同上 | 改為 `test_team_content_transfer_is_retired_and_project_stays_personal`：驗證正式路由表不含舊迁入路由、由 `retired_teams` 承接；迁入相關請求 410；個人項目、歷史任務與費用歸屬不變 | PASS |

未修改任何授權、退役策略、QC、計費或模型選擇的產品邏輯（#8 除外）。

## 2. 產品缺陷 #8 修復

`update_shot`（`backend/app/api/projects.py`）新增 `native_narration_resync` 分支，條件全部成立才觸發：

1. 請求只改旁白、未帶 `segment_script`（帶腳本的彈窗流程沿用既有正規化）；
2. 旁白去除首尾空白後與原值不同；
3. `_kepu_seedance_native_audio(project)` 為真（與生成、合成共用同一判斷；`image_text` 與外部 TTS 模式不觸發）。

觸發後：
- 以 `replace_narration_in_script` + `apply_segment_script_edit` 把新旁白寫回該鏡的生成來源（`segment_script` 優先、否則 `video_prompt`；BGM 以該鏡 mood 正規化，重複編輯穩定），同步 `video_prompt` 與時長（照常 clamp）；
- 作廢該鏡 `video_url` 與依賴舊影片的 `last_frame_url`（實體檔案保留，不刪除）；鏡頭 `VIDEO_READY → IMAGE_READY`；
- 分鏡圖、`image_ark_url`、隱私跳過結論保留（畫面未變）；其他鏡頭不動；
- 既有 `_demote_after_edit` 依素材進度將專案退回 videos 階段（`IMAGE_READY`），成片作廢。

外部 TTS 模式行為不變（刪除整片連貫音軌、清空 `audio_url`、退回 `SCRIPT_READY`，影片保留）。

測試（PG16）：外部 TTS 改旁白、內建口播改旁白（影片／尾幀作廢、腳本同步、圖與其他鏡頭不變、舊檔仍在、專案 `IMAGE_READY`）、內建口播旁白未實際變更（全部不變、仍可合成）、改首幀提示詞。新增的內建口播測試已在未修復的 HEAD 副本上確認失敗（紅），修復後通過（綠）。

## 3. FIX 01–05 最終狀態（本次一併提交）

| FIX | 內容 | 狀態 |
|---|---|---|
| 01 | 影片檔名不含 Windows 非法字元（`local-video:job-1` → WinError 87） | PASS |
| 02 | `SdCppVideoAdapter` 真實引擎契約：`generating → running`、`result.b64_json` 嚴格解碼、空／壞／非影片拒收、`data:` URI 下載 | PASS |
| 03 | RTX 5090 + `sd-server.exe` 正式鏈實機驗收（無程式修改） | REAL_ENGINE／ADAPTER／QC／FRONTEND_PLAYBACK／GPU_RELEASE PASS |
| 04 | 以完整 task_id 的 SHA-256 命名 + ownership sidecar；不因大小重用、不把舊片交給新任務；舊檔／舊 URL 保留 | PASS |
| 05 | 依實際內容判定容器：MP4 → `.mp4`/`video/mp4`、WebM → `.webm`/`video/webm`、Matroska VP8+PCM → remux WebM+Opus、無法辨識 → `.bin` 交 QC 拒收；前端下載依 Content-Type 決定副檔名（單片與 ZIP） | PASS |

## 4. 測試結果（2026-12-08，本機 PostgreSQL 16.16，`printfilm_uat_test`，`REQUIRE_E2E_INFRA=1`）

| 範圍 | PASS | FAIL | SKIP |
|---|---:|---:|---:|
| 原十項失敗（#9/#10 為改寫後測試） | 10 | 0 | 0 |
| 原依賴集合（同一命令；原 556 項 + 本次新增 4 項） | 560 | 0 | 0 |
| 科普 `test_kepu_*` + UNI-04 + native audio 相關 | 233 | 0 | 0 |
| FIX 01/02/04/05 + Local Video Adapter | 82 | 0 | 0 |
| UNI-08／09／10（SQLite 42 + PG16 42 + 1） | 85 | 0 | 0 |
| Backend CI（workflow 37 檔） | 477 | 0 | 1（既有：需操作員啟用的 LM Studio live 測試） |
| Frontend `npm test` | 394 | 0 | 0 |
| Frontend `npx tsc -b`／`npm run build` | exit 0／exit 0 | | |

連線核對：`current_database()=printfilm_uat_test`、`current_user=printfilm_uat`、`server_version=16.16`、SQLAlchemy dialect `postgresql`；未連線 `printfilm_uat`。

Chrome 158 實際播放（`fix05-pg/chrome_playback_download.json`，正式 FastAPI + PG16 + `/static`）：新 `.webm`（`video/webm`，音訊解碼）、新 `.mp4`（`video/mp4`）、舊 URL 皆可播放，下載副檔名依 Content-Type。本次修改未觸及影片發佈或下載程式路徑，未重跑。

## 5. 狀態區分

| 狀態 | 項目 |
|---|---|
| PASS | §1 十項、§3 FIX 01–05、§4 全部測試範圍 |
| SKIP | `test_live_local_agent_acceptance.py`（需操作員啟用 LM Studio，CI 同樣 skip；先前已於 RTX 5090 實機通過） |
| NOT_RUN | Safari／iOS 播放；完整全量測試（約 2 小時，依指示不執行）；正式部署環境（nginx 同源、OSS）下的影片發佈 |
| EXTERNAL_BLOCKED | macOS 遠端控制（無 macOS 測試機）；雲端文字 API 實機（無金鑰） |
| REAL_MACHINE_PENDING | 以正式平台全鏈（PostgreSQL + 登入 + Production 面板派發 → sd-server → QC → Canvas 回寫）在 RTX 5090 上的影片生成驗收 |

## 6. 已知限制

- FIX 04 之前產生的舊檔（如 `v_3_00000000.mp4`，實為 Matroska）保持原名與原 URL，伺服器仍回 `video/mp4`，下載副檔名亦為 `.mp4`；新任務一律正確命名。
- Remux 後時長因 Opus 補幀略增（1.583 s → 1.632 s），影像幀逐幀相同；引擎改輸出 Opus 或無音訊可省去 remux。

## 7. 未提交內容（刻意排除）

`.work/real-machine/evidence/`、`backend/static/generated/`、`frontend/dist/`、本機 PostgreSQL 密碼與連線設定（位於 Repository 外、僅目前 Windows 使用者可讀）。

## 8. Commit 與 CI

- 整合 Commit：`99e668993aa3054fd652e67edaa3b86c9456c1da`（`fix(filmprint): close final regression and real-machine blockers`），fast-forward 推送 `ad1f173..99e6689`，未 force push、未修改 main、無 PR。
- GitHub Actions：[run 47907614866](https://github.com/kevin781130-netizen/printfilm/actions/runs/47907614866)（push，`99e6689`）`completed / success`：

| Job | 結果 | 測試 |
|---|---|---|
| Backend routing and credential isolation（Ubuntu，PostgreSQL 16 service，`REQUIRE_E2E_INFRA=1`） | success | 476 passed、2 skipped |
| Admin model settings tests and production build | success | 54 passed，build 通過 |
| Frontend unit tests and production build | success | 394 passed，build 通過 |

CI 的 2 個 skip 與前一次 run（`ad1f173`，[47810564132](https://github.com/kevin781130-netizen/printfilm/actions/runs/47810564132)）完全相同，非本次新增：`test_gpu_lease.py:322`（Windows kernel32 專屬，Linux 上不適用；本機 Windows 實際執行通過）與 `test_live_local_agent_acceptance.py:46`（需操作員啟用 LM Studio）。

本記錄以獨立的文件 Commit 補記（Commit 無法包含自身 SHA）。
