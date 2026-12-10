> 2026-12-11 恢復補記：本文件保留歷史驗收；04:14 之後的真實 H3 影片與部分 Gate 已找回。最新逐項狀態、未完成任務與啟動方式以 [當機恢復與推送報告](FILMPRINT_CRASH_RECOVERY_AND_PUSH_REPORT.md) 及 [恢復 checkpoint](FILMPRINT_RECOVERED_CHECKPOINT.json) 為準。本輪未重跑測試或生成。

# FILMPRINT Release Candidate 最終驗收報告（Final Knife 03）

日期：2026-12-10 ｜ 分支 `feat/model-library-bootstrap-20261207` ｜ 起點 `58270f9` ｜ 最終狀態：**`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`**（H3 實機因 RAM 不足 BLOCKED；其餘必要閘門有真實證據）

## 1. 參考圖安全缺口

結論（修復前）：Studio 私有素材在生成時被複製到公開的 `static/generated/p0/tools/u{id}/`（12 位 hex 檔名）→ 私有素材可重新暴露；副本從不回收；OSS 啟用時更會上傳成 public-read。外部 Provider（TokenFree）確實需要可取用的 URL；本機引擎（ComfyUI、H3 `sd-server`）本來就直接讀本機檔案。

修復（最小、不重寫儲存）：
- 參考圖暫存改存 `backend/private_media/tools/u{id}/`（static 之外）；舊公開位置的 12 hex 檔案啟動時遷入；`GuardedStaticFiles` 對該路徑一律 404；生成工具的**輸出**（collage_／frame_）維持公開（使用者結果）。
- `publish_public`：私有輸入絕不發布到 static／OSS，只給外部 Provider **短效簽名網址** `/api/ref/{token}`：用途限定（單一檔案、僅 `tools/` 前綴）、15 分鐘過期、最多 5 次取用、HMAC 防竄改，與登入 JWT／媒體 Cookie 的金鑰與用途互不通用。
- 本機 Provider（`storage.local_path_from_url`、ComfyUI `_platform_static_path`）直接把簽名網址或內部路徑解析為本機檔案，不走 HTTP、不消耗次數。
- 回收：24 小時 TTL 清掃（啟動時與每次儲存時；期間仍可供重試恢復）。
- 測試 `test_reference_media_security.py`（10 項）：匿名、竄改、負載竄改、過期、重複使用上限、不可重導向到其他私有檔、Cookie 令牌不可冒用、舊檔遷移、TTL 清掃、本機解析。真實後端：參考圖僅落 `private_media/tools`，舊公開路徑匿名 404。
- 限制：以真實 ComfyUI 引擎消費簽名網址的端到端未實測（UAT 未啟動引擎控制器，任務因 `ENGINE_HOOK_NOT_CONFIGURED` 失敗，屬環境）；由單元測試與 H3 解除後的矩陣覆蓋。

## 2. Studio 真實瀏覽器驗收

Playwright 無頭 Chrome，獨立 Profile，**經正式登入表單**（未注入 Token），同源反向代理模擬生產 nginx。全 PASS：
登入並自動建立 HttpOnly／SameSite=Lax 媒體 Cookie（TTL≈900s）；畫布經 UI 匯入圖／影／音，縮圖載入；影片播放與拖曳（Range 206）；音訊播放；專案重新載入；Cookie 清除後媒體 401、刷新事件後恢復；後端重啟後媒體完整；使用者 B 開啟 A 的專案被拒、其媒體請求 404；UI 登出後 Cookie／Token 清除且媒體 401。
發現：Vite 開發伺服器（5173）未代理 `/static`，相對媒體網址在純開發模式下打到前端埠（既有開發限制，生產同源不受影響）；驗收改用同源代理。

## 3. MCP-01 至 MCP-06

| 項 | 結果 |
|---|---|
| MCP-01 Protocol | PASS：官方 MCP Python SDK 2.3.0 經 HTTP 完成 initialize／tools/list(18)／ping／tools/call；版本協商（2024-11-05、未知版本回退）、通知 202、未知方法 -32601。**修復缺陷**：錯誤原本只回 `{"detail":…}`，標準客戶端讀不到內容；現回 JSON-RPC 錯誤信封（保留 `detail`），測試已加強 |
| MCP-02 Authentication | PASS：無 Token 401、無效 Token 401、非管理員 403；預設唯讀；寫入需 `allow_write`；專案範圍；跨專案／管理員不隱含專案權限皆拒；錯誤與結果無憑證洩露 |
| MCP-03 工具契約 | PASS（18 工具全列出）：讀取類 6 項＋prepare_video 成功；寫入類資產／確認／分鏡／Previs 成功；`evaluate_shot_qc` 無影片時回 `MISSING_VIDEO_OUTPUT`（預期）；派發／取消／重試／狀態／記錄／重拍僅驗證契約拒絕（偽模型、過期 SHA），**未派發真實 GPU 任務** |
| MCP-04 外部 Client | 官方 SDK 已驗證；Claude Code／Codex／VERA **待驗證**（未改動其設定）。MCP 與 REST 共用：REST 讀到 MCP 建立的資產與分鏡、GPU Lease 狀態一致、無第二套任務機制（動作路由到 `production_lifecycle`／`dispatch_production_video`） |
| MCP-05 實際工作流 | PASS（真實 UAT 資料庫）：模型探索→狀態→建資產→確認→建分鏡→Previs→QC→狀態；影片派發／取消／重試等待 H3 |
| MCP-06 文件 | `docs/PRINTFILM_MCP_CONNECTION_GUIDE.md`（無真實 Token） |

## 4. H3-01 至 H3-16

資源重測：可用 RAM **43.0 GB**（需約 49 GB）、Commit 剩 82.8 GB、VRAM 已用約 2 GB。未載入、未終止任何程式。H3-01～H3-16 全部 **BLOCKED**（需真實 H3 產物與雙向 GPU 交接）。

## 5. 最終回歸

| 閘門 | 結果 |
|---|---|
| Backend 完整 | 3620 passed／0 failed／0 errors／13 skipped（基準 3610＋10 新測試，同一組 13 項 skip） |
| Frontend | 401/401；tsc、lint 通過（本輪無前端程式變更，沿用 Knife 02 build 證據） |
| Admin | 76/76（本輪無變更，沿用） |
| Database Migration Check | 通過 |
| `git diff --check` | 通過 |

## 6. 剩餘阻塞

1. H3 真實影片全矩陣：需可用 RAM ≥ 約 49 GB。
2. Claude Code／Codex／VERA 接入：待驗證（非必要閘門）。
3. 真實 OSS 雲端：無憑證未測。
4. 簽名參考網址由真實 ComfyUI／上游 Provider 消費的端到端：待引擎可用時驗證。

## 7. 授權自動資源回收（Final Release Gate）

已建立受保護清單（Claude Code 程序樹、PowerShell／終端、其他開發 Agent：codex、agy、DeepSeek Harness、PostgreSQL、系統服務、Avid Link／UA Connect 等音訊工具）後，只關閉非必要應用：Chrome、Edge、ChatGPT、Steam、Quark、百度網盤、LINE、Epic 啟動器、LM Studio（閒置、無載入模型）、NVIDIA Overlay、Yamaha Device Center（被一併關閉，無未儲存資料）。
可用 RAM 由 44.7 GB 提升至 47.5～48.5 GB（波動），仍低於 49 GB 目標（H3 約 40.8 GB 常駐＋8 GB 看門狗底線）。其餘占用多屬受保護程序，依授權條款不再取得更多；未降低門檻、未強載。H3-01～H3-16 維持 BLOCKED。
最終狀態不變：`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`（`RELEASE_BLOCKED`：僅剩 H3 硬體資源）。
