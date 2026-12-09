# FILMPRINT Final Knife 報告

日期：2026-12-10 ｜ 分支 `feat/model-library-bootstrap-20261207` ｜ 起點 `c166e91` ｜ 最終狀態：**`RELEASE_BLOCKED`**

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
