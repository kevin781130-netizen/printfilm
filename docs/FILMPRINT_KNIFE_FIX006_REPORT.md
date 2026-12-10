# KNIFE FIX-006 — Studio 私有媒體預覽修復

日期：2026-12-11（Asia/Taipei）  
結論：**FIX-006 PASS**（15 個必要 Gate 全通過；Member 條件未成立，明列 NOT RUN）

## 1. 預檢與修改範圍

- 分支：`feat/model-library-bootstrap-20261207`。
- 開始／結束 HEAD：`d4a957fa4b7ac8c3f3528706b631deb6278bb889`，完全符合指定基準。
- 目標 `frontend/vite.config.ts` 開始時沒有 staged／unstaged 修改；Admin 已有明確 `/static` Proxy。
- **唯一修改的產品檔案：`frontend/vite.config.ts`，新增 8 行。**
- 新增本報告與 `.work/real-machine/fix-006/` 本機驗收程式／證據；沒有修改既有審計報告。
- `admin/vite.config.ts`、StudioNodeCard、mediaUrl、mediaSession、Backend 全部未改。
- 原四個未追蹤檔與三個 #593 私有素材逐檔 SHA256 一致；沒有修改帳號、權限、成員、邀請或既有素材。
- 未 Commit／Push、未修改 MAIN、未合併／重置／清理分支；staging 沒有變更。

## 2. 根因與最小修復

Studio 節點保存 `/static/generated/p593/studio_...` 相對 URL，5173 沒有該 Proxy 時會走 Vite SPA fallback，原本回 200 text/html，造成檔名／節點存在但圖影音無法解碼。

本輪完整閱讀指定五個檔案後，只複用 Admin 已存在的 `/static` 設定：target=`http://127.0.0.1:8000`、changeOrigin=true，沒有 rewrite、Cookie rewrite、header 過濾或任何公開靜態 mount。Proxy 將原路徑、Cookie、Range／If-Range 交給既有 Backend，權限繼續由 GuardedStaticFiles 判斷。

原本的 `/api` 使用方式沒有變：Frontend 現有 API_BASE 仍走既有 Backend；本輪沒有新增 `/api` Proxy 或改 API 呼叫。所有**媒體 Gate** 都驗證 5173 URL；沒有用 8000 的私有媒體成功代替前端通過。

```diff
diff --git a/frontend/vite.config.ts b/frontend/vite.config.ts
index 8b0f57b..9a9db05 100644
--- a/frontend/vite.config.ts
+++ b/frontend/vite.config.ts
@@ -4,4 +4,12 @@ import react from '@vitejs/plugin-react'
 // https://vite.dev/config/
 export default defineConfig({
   plugins: [react()],
+  server: {
+    proxy: {
+      '/static': {
+        target: 'http://127.0.0.1:8000',
+        changeOrigin: true,
+      },
+    },
+  },
 })

```

## 3. 真實 5173 媒體驗收

入口：`http://127.0.0.1:5173/drama/projects/593/printfilm-studio`。使用既有 Owner UAT 憑證，正常表單登入；單一 Headless Chrome、停用 GPU，加載既有素材，不上傳或生成新素材。沒有臨時代理伺服器。

所有下列回應 URL 均以 `http://127.0.0.1:5173/static/generated/p593/` 開頭。雜湊與預檢的本機既有檔案完全相同。

| 媒體 | HTTP | Content-Type | Bytes | SHA256 |
|---|---:|---|---:|---|
| PNG | 200 | image/png | 1735 | b1c715270fdeb0d7fe7c57257a8def60271275e9e726dee06c038bde45c863a9 |
| MP4 | 200 | video/mp4 | 30465 | b99b9c508c4274e8f38ff06b996a35d5ef12a530d9e6ac4996c3698164bc83b4 |
| MP3 | 200 | audio/mpeg | 16526 | 134ae77eb5880c30524a073e6b8ea057d6f10466142a3a4d4c3181d7f4d7b7cd |

- PNG：naturalWidth=320、naturalHeight=240、complete=true；F5 後仍正常顯示。
- MP4：readyState=4、duration=2 秒、media error=null；metadata 正常。
- MP3：readyState=4、duration=2 秒、media error=null；metadata 正常。
- 已視覺檢查 `owner-593-after-reload.png`，圖片色條與影片畫面可見，音訊顯示 0:02。
- 沒有將 200 text/html 當成任何媒體 PASS。

## 4. Cookie、Range 與權限

- Owner 的媒體 fetch 沒有附加 Authorization header，只使用登入後的既有 pf_media Cookie，三種媒體均 200。
- Cookie metadata：HttpOnly、Path=/、SameSite=Lax、domain=127.0.0.1；本機 HTTP secure=false。Cookie 值、密碼與 Token 不寫入報告。
- 回應仍為 `Cache-Control: private, no-store`，沒有把私有檔改為公開。
- Range `bytes=0-1023` → **206 video/mp4**，`Content-Range: bytes 0-1023/30465`、`Content-Length: 1024`、`Accept-Ranges: bytes`，實際 1024 bytes。
- Range＋有效 If-Range（Owner 回應的 ETag）→ **206**，Content-Range 正確。
- Range＋失效 If-Range → **200 video/mp4**，完整 30465 bytes，沒有錯誤回局部內容。

| 身分／情境 | 結果 | 驗證方式 |
|---|---|---|
| Owner | PASS：三種媒體 200 | 真實表單登入，5173 同源 Cookie 請求 |
| Anonymous | PASS：三種媒體 401 | 5173 fetch credentials=omit，不送 Cookie 或 Bearer |
| 未授權使用者 | PASS：三種媒體 404 | 既有 UAT B 正常登入；未更動帳號或 Project 593 權限 |
| Member | NOT RUN | 唯讀 sharing 查詢顯示只有 Owner 708。沒有合法既有 Member 可以驗證，因此沒有建立邀請或新增成員 |

Member 是使用者指定的條件式 Gate，本輪條件不成立；沒有以 Owner 冒充 Member PASS。

## 5. 資料與資源保護

驗收瀏覽器設定了攔截器，除登入／媒體 session Cookie 外禁止所有 mutation，並禁止推論／生成／派發／模型 load/unload。這避免素材自然尺寸讀取後的任何畫布自動保存。實際沒有發出需要攔截的資料寫入：blocked_mutations=0。

兩次由真實頁面讀到的 #593 canvas 均為 version=13，文件 SHA256 均為 `0a5e3d4d9f31628770f5fb3388ee34d1b0ca899ab4125ffdbbb8cb60713acc55`，沒有 DB 內容或版本改動。三個實體素材的大小／SHA256 與預檢一致。沒有建立／修改邀請、成員或帳號。

Scheduler、Poller、Watchdog 在驗收前後皆 disabled。沒有啟動 Backend 或 Controller、沒有操作 GPU 模型；只讓現有 Vite 套用設定，沒有啟動第二套服務。驗收瀏覽器已關閉，原 UAT 服務保持運行。

## 6. 回歸與 Build

| 檢查 | 結果 |
|---|---|
| Frontend TypeScript：`npx.cmd --no-install tsc -b` | PASS，exit 0 |
| Frontend Build：`npm.cmd run build`（含 tsc -b） | PASS，exit 0 |
| diff 格式檢查 | PASS，git diff --check |
| 原畫布 URL／刷新 | PASS，5173 #593 媒體正常，canvas version／SHA 不變 |
| 既有 API 接線 | PASS，5173 頁面正常取得 info、canvas、tools/config、media-models，均沿原 API_BASE 回 200 |
| 既有公開媒體 URL | PASS，5173/static/templates/covers/anim_3d.png 回 200 image/png |
| Vite 首頁／client | PASS，5173/ 回 HTML、/@vite/client 回 JavaScript，Proxy 未攔截其他路徑 |

Build 有 `INEFFECTIVE_DYNAMIC_IMPORT`（drama.ts 同時靜態／動態匯入）與大於 500 kB chunk 警告，沒有編譯錯誤；本輪不擴大修復範圍。完整輸出：`.work/real-machine/fix-006/frontend-build.log`。

## 7. 必要 Gate 收據

| Gate | 結果 |
|---|---|
| owner_image | PASS |
| owner_video | PASS |
| owner_audio | PASS |
| image_natural_size | PASS |
| video_metadata | PASS |
| audio_metadata | PASS |
| cookie_forwarding | PASS |
| range_206 | PASS |
| if_range_matching | PASS |
| if_range_stale | PASS |
| reload | PASS |
| anonymous_401 | PASS |
| unauthorized_404 | PASS |
| canvas_unchanged | PASS |
| existing_api_wiring | PASS |

本輪僅宣稱 **FIX-006 PASS**，不把其他審計缺陷（例如協作 Redis、模型來源標示）算成已修復，也不宣稱生成驗收通過。

## 8. 原有工作保留與交接

以下原有未追蹤檔全部保留、SHA256 不變：

- `backend/static/mock/audio_47c0627d.mp3`
- `docs/FILMPRINT_FULL_PRODUCT_UAT_AUDIT.md`
- `docs/FILMPRINT_ROUND_03_FINAL_ACCEPTANCE.md`
- `docs/FILMPRINT_ROUND_03_FREEZE_DIAGNOSTICS.md`

保留證據：`preflight.json`、`uat-results.json`、`final-proof.json`、`owner-593-after-reload.png`。預檢保護的其他產品檔案也逐檔比對雜湊，沒有變更。

本輪產品變更留在工作樹中，**未 Commit、未 Push**，等待批准。
