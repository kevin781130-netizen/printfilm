> 2026-12-11 恢復補記：本文件保留歷史驗收；04:14 之後的真實 H3 影片與部分 Gate 已找回。最新逐項狀態、未完成任務與啟動方式以 [當機恢復與推送報告](FILMPRINT_CRASH_RECOVERY_AND_PUSH_REPORT.md) 及 [恢復 checkpoint](FILMPRINT_RECOVERED_CHECKPOINT.json) 為準。本輪未重跑測試或生成。

# FILMPRINT Final Knife 報告

日期：2026-12-10 ｜ 分支 `feat/model-library-bootstrap-20261207` ｜ 起點 `c166e91` ｜ 最終狀態：**`RELEASE_BLOCKED`**（工程已完成，`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`）

## 1. Studio 本機儲存實作

- `printfilm_studio/integration/assets.py::upload_asset`
  - OSS 已啟用：沿用既有 OSS 上傳；失敗回 502，**不會**靜默改存本機。
  - OSS 未啟用：寫入既有媒體目錄 `static/generated/p{project_id}/studio_<uuid4>.<ext>`（沿用既有 `storage` 路徑、`read_asset_file`、授權讀取接口，不另建儲存系統）。
- 安全：登入＋專案可寫權限（既有）；檔頭魔數核對聲明 MIME（OSS／本機皆適用，腳本與可執行檔無法偽裝）；沿用 20/30/100 MB 限制並在寫入時再次計數；儲存檔名只用 uuid4，客戶端檔名僅展示且去除目錄成分；目錄須在 static 內且非符號連結；`.part`→fsync→`os.replace` 原子寫入，中斷或 DB 失敗皆清理。
- 刪除資產時回收本機上傳檔（仍被素材庫導入副本引用則保留）。
- 單元測試 `test_studio_local_upload.py`（20 項）；移除舊的「OSS 未啟用回 503」斷言。前端無變更。

## 2. 無 OSS 環境正式 E2E（真實 UAT 後端＋PostgreSQL，OSS 未設定）

| 項目 | 結果 |
|---|---|
| 圖片／影片／音訊匯入（落地檔 SHA256 與來源一致） | PASS |
| 預覽與下載（`/static` 取回位元組一致） | PASS |
| 授權讀取（既有 `/projects/{id}/media/assets/{aid}`）：擁有者 200、他人 404、匿名 401 | PASS |
| 跨用戶隔離（他人上傳／列出／刪除皆 404）、匿名上傳 401 | PASS |
| 非法檔（HTML 冒充 PNG、PE 頭冒充 MP4、`text/html`）與超限（>20 MB）皆 422，無殘留 `.part` | PASS |
| Canvas 引用、儲存、重開 | PASS |
| 後端重啟後素材持久（SHA256 相同）與畫布引用保留 | PASS |
| 刪除：記錄與檔案回收、之後讀取 404 | PASS |
| FFprobe 核對匯入影片：h264 320×240 12 fps＋aac，2.00 s | PASS |
| Studio 專案 ZIP 匯出 | **無此產品路徑**（只有科普 `/api/projects/download-zip`，已於前輪驗證）；依範圍未新增功能 |

證據：`.work/real-machine/s7/final/results.json` 的 `knife.storage.*`（gitignored）。

**已知殘餘風險（需決定）**：`/static/generated/...` 為公開靜態路徑，與產品內所有生成媒體一致；上傳檔名是 128 位元不可猜 uuid（能力式 URL），但**持有 URL 者無需登入即可取得**。要做到「私有素材不可經無授權靜態 URL 存取」須讓 UI 的縮圖（目前以 `<img src=asset.url>` 直連）改為帶授權的 blob 讀取，屬前端與路由改動，超出本輪範圍，未做。授權讀取接口已可用且通過隔離測試。

## 3. OSS 相容性

OSS 啟用路徑由單元測試覆蓋（上傳成功沿用雲端 URL、金鑰與 `generated/p{id}/` 前綴不變、OSS 異常回 502 且不落本機）。**真實 OSS 雲端實機：未測**（無憑證），不偽造成功。

## 4. H3-01 至 H3-16

資源安全閘門（實測，唯讀）：可用 RAM **40.3 GB**（總 63.4 GB）、VRAM 約 30 GB 空閒、Commit 剩 78.5 GB、E: 384 GB／C: 19.4 GB、18090 可綁定、無 GPU 遊戲、VERA 閒置。H3 需約 40.8 GB 常駐＋8 GB 看門狗底線，約 **49 GB**；上一輪已實測載入時可用 RAM 約 4 秒內由 32.6 GB 掉到 8.0 GB（含 `--mmap`）。以 40.3 GB 載入必然再觸底，故不強載，亦未終止任何使用者程式。

| 項 | 狀態 |
|---|---|
| H3-01 T2V／H3-02 I2V／H3-03 本機首尾幀（真實） | BLOCKED（RAM）；首尾幀 base64 路徑已有單元測試與前輪真實 400→修復證據 |
| H3-04 Production 派發／H3-05 TaskRun 流轉／H3-06 QC／H3-07 Canvas 回寫 | BLOCKED（需真實 H3 產物） |
| H3-08 真實引擎取消／H3-09 重試 | BLOCKED |
| H3-10 ComfyUI→H3／H3-11 H3→ComfyUI 交接 | BLOCKED |
| H3-12 正常完成後租約釋放 | BLOCKED；失敗／重啟路徑已驗證 |
| H3-13 預覽播放／H3-14 合成匯出／H3-15 含 H3 的 ZIP／H3-16 重啟後完整 | BLOCKED |

可用 RAM 實測由使用者應用占用約 25 GB（Chrome 35 程序 5.8 GB、Claude 1.7 GB、ChatGPT 系列約 1.6 GB、其餘小量）；需再釋放約 **9 GB** 才達標。

## 5. 真實影片產物證據

無（H3 未能載入）。非 H3 的真實影片證據：科普 `image_text` 成片 `final.mp4` sha256 前綴 `ebbcb594d3be6b6d`（前輪）。

## 6. GPU Lease／交接證據

失敗與重啟路徑的租約釋放：已驗證（單元＋真機，前輪）。正常完成路徑與雙向交接：未實測（H3 BLOCKED）。本輪結束時租約檔乾淨、後端已停止。

## 7. 最終回歸

| 閘門 | 結果 |
|---|---|
| Backend 完整 | 3593 passed／0 failed／0 errors／13 skipped（同前 13 項既有 skip：12 項已停用團隊、1 項即時 LM Studio），無新增 skip |
| Studio Upload／Authorization／Security／Persistence／GPU Lease／H3 Adapter 定向 | 298 passed |
| Frontend | 399/399；lint exit 0；build exit 0 |
| Admin | 76/76；lint exit 0；build exit 0 |
| Database Migration | `prepare_media_schema.py --check` exit 0（唯讀） |
| `git diff --check`／`compileall` | 通過 |

## 8. 剩餘阻塞

1. H3 真實影片全矩陣（H3-01～16）：需可用 RAM ≥ 約 49 GB，目前 40.3 GB。
2. （可選）真實 OSS 雲端實機：需 OSS 憑證。
3. （待決定）本機上傳檔的靜態 URL 為能力式而非授權保護（見 §2）。

## 9. 解除 H3 阻塞

關閉 Chrome／ChatGPT／Spotify／Steam 網頁元件等，使可用 RAM ≥ 約 49 GB，LM Studio 保持未載入；啟動棧 `PRINTFILM_STUDIO_ENABLED=true bash .work/real-machine/engines/start_engine_uat_comfy.sh start`，沿用記憶體看門狗，依 H3-01→16 順序執行。進度在 `.work/real-machine/release-recovery/checkpoint.json`。

---

# Final Knife 02：私有素材存取安全

## A. 問題與結論

Knife 01 把 Studio 上傳放在公開的 `static/generated/p{id}/`，知道網址者不需登入即可下載。本輪已關閉：**Studio 上傳的私有素材不再位於任何公開靜態目錄，任何 `/static` 路徑都需通過授權。**

## B. 設計

- 儲存位置：`backend/private_media/p{project_id}/studio_<uuid>.<ext>`（不在 static 之下，已加入 `.gitignore`）。**無論 OSS 是否啟用，Studio 上傳都不送 OSS**（OSS 物件為 public-read，會形成新的公開通道）。
- 資產 URL 保持 `/static/generated/p{id}/studio_<uuid>.<ext>`（畫布引用、歷史資料、前端無需改資料格式）；`GuardedStaticFiles` 取代原 `/static` 掛載，攔截所有 `generated/` 下含 `studio_` 的路徑，授權後才出檔，其餘路徑行為不變。
- 授權：Bearer（腳本）或短時媒體 Cookie；每次請求重新核對「資產存在＋使用者仍有該專案存取權」，被移出專案立即失效。不存在與無權限一律不區分（401 未登入／404 其餘）。GET、HEAD、Range 走同一套檢查；回應 `Cache-Control: private, no-store`、`nosniff`；寫入方法 405。
- 媒體 Cookie：`POST /api/auth/media-session`（需登入）→ 204＋`pf_media`（HttpOnly、SameSite=Lax、HTTPS 時 Secure、15 分鐘、HMAC 簽名，綁使用者 ID，派生金鑰與登入 JWT 不同）；`DELETE` 清除。**不是登入令牌，不出現在 URL。**
- 前端：`lib/mediaSession.ts` 於啟動／登入／登出事件同步（每 10 分鐘刷新）；首屏先申請再渲染；`lib/mediaUrl.ts` 讓私有素材的 `fetch`／圖片 `crossOrigin` 帶 Cookie；原生 `<img>/<video>/<audio>` 不需改，Range 與拖曳由 Starlette `FileResponse` 提供。不使用 Blob URL，故無 Blob 生命週期問題。
- 歷史資料：啟動時把舊位置（公開 static）的 `studio_*` 檔案原子搬入私有目錄（冪等）；搬遷前這些檔案已被攔截層擋住，不會公開。
- 服務端內部讀取（FFmpeg、參考圖、`read_asset_file`、ComfyUI provider）以 `private_media.resolve_private` 映射到私有檔（拒絕符號連結與越界）。
- 素材庫導入副本共享同一檔案：任一引用該 URL 的專案可存取即可；刪除最後一個引用才刪檔。

## C. 真實安全驗收（真實後端＋PostgreSQL，OSS 未啟用，中間重啟）

21 個 `knife2.private.*` Gate 全 PASS（證據 `.work/real-machine/s7/final/results.json`）：

| 項目 | 結果 |
|---|---|
| 上傳圖／影／音：落私有目錄、SHA256 一致、公開 static 下無檔 | PASS |
| 擁有者（Cookie／Bearer）200；他人 404；匿名 401 | PASS（圖／影／音） |
| HEAD：擁有者 200／匿名 401／他人 404；Range：206＋正確 `Content-Range`／匿名 401／他人 404 | PASS |
| 影片拖曳（中段、末段 suffix Range 位元組正確）；FFprobe h264 320×240 2.0s | PASS |
| 13 種 URL 變形（大小寫、百分號編碼、`./`、`//`、`..`、反斜線、`::$DATA`、尾斜線、目錄、他專案路徑、`/api/static/...`）匿名皆無法取得 | PASS |
| 已知完整 UUID 網址：他人 404、匿名 401；竄改簽章／換使用者 Cookie 401 | PASS |
| 公開媒體（一般生成檔）匿名仍 200，無回歸 | PASS |
| 授權 API 讀取（既有接口）擁有者 200／他人拒絕／匿名拒絕 | PASS |
| Canvas 引用保存、重開、後端重啟後仍在 | PASS |
| 歷史公開位置的檔案：重啟前匿名 401，重啟後被遷入私有目錄且擁有者可讀 | PASS |
| 刪除回收（含共享副本：刪原件保留、刪最後引用才刪檔） | PASS |
| 簽發 Cookie：匿名 401；HttpOnly、SameSite=Lax；非 JWT | PASS |

單元／回歸：`test_private_media_static_bypass.py`（17）、`test_studio_local_upload.py`（20，含「OSS 啟用也不送 OSS」）。

## D. 既有私有素材是否有同類繞過

- 已關閉：Studio 上傳（含歷史檔）。
- **仍為公開，屬既有設計，未改**：Studio 生成參考圖被複製到 `static/generated/p0/tools/u{id}/`（`save_upload`→`publish_public`），因為上游模型供應商必須能以公開 URL 取得參考圖；檔名為 48 位元隨機。要改成短時簽名 URL 需動生成管線，超出本輪「最小修復」範圍。這是使用者主動發起生成時才產生的對外副本。
- 一般生成媒體（分鏡、成片等）為公開能力 URL，屬產品既有契約，未變。
- OSS 模式：Studio 上傳不進 OSS；其他經 OSS 的生成媒體維持既有 public-read 行為。

## E. 未能驗證／偏差（如實）

- **未做瀏覽器 UI 實測**：以真實瀏覽器開啟畫布驗證縮圖／播放需把登入令牌注入頁面，被安全分類器拒絕，因此未繞過。Cookie 授權的圖／影／音／Range 已在 HTTP 層以真實後端驗證，前端改動以型別檢查、lint、建置與 401 項前端測試保障；建議人工在瀏覽器開一次畫布確認縮圖與影片拖曳（開發環境 5173→8000 跨埠，Cookie 同站可用）。
- 真實 OSS 雲端：未測（無憑證）。
- Studio 無 ZIP 匯出，依範圍未新增；既有匯出契約未動。

## F. 最終回歸（本輪）

| 閘門 | 結果 |
|---|---|
| Backend 完整 | 3610 passed／0 failed／0 errors／13 skipped（基準 3593＋17 新測試；同一組 13 項 skip） |
| Frontend | 401/401（基準 399＋2）；tsc、lint、build 通過 |
| Admin | 76/76；tsc、lint 通過 |
| `git diff --check` | 通過 |

## G. H3

資源重測：可用 RAM **37.1 GB**（需約 49 GB），Commit 剩 74.9 GB，VRAM 已用 2.2/32.6 GB，無 LM Studio／Cubase。H3-01～16 維持 BLOCKED，未載入、未終止任何程式。

## H. 最終狀態

`RELEASE_BLOCKED` → 僅剩 H3 硬體資源阻塞：**`ENGINEERING_COMPLETE_PENDING_H3_REAL_MACHINE_ACCEPTANCE`**

## I. 部署注意

- `backend/private_media/` 是使用者資料：必須持久化並納入備份（與 `static/generated/` 同級對待）；容器部署需掛載為卷。
- 反向代理（nginx `location /static/`）已轉發至 API，不得改為由 nginx 直接讀磁碟，否則會繞過授權；也不要在代理層對 `/static/` 去除 Cookie。
- 生產為同源時 Cookie 自動帶上；API 與前端不同站（跨站）時私有素材預覽需另行處理（SameSite=Lax）。
- 升級後首次啟動會自動遷移歷史 `studio_*` 檔案；無需手動步驟，無資料庫結構變更。
