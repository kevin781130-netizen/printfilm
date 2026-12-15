# KNIFE 03｜共用角色定型 UI 交付報告

- 分支：`feat/filmprint-character-identity-20261214`，基線 `5b6b8ab77fd23c22ea8edbde0051217f8895aeeb`
- 實作 Commit：`051b85459556fbefb31451d14d28dde533ce7f92`（功能）、`87f825b426de70e30f83884302f334bfcadfdb3a`（提示固定於可視區）；本報告為其後的獨立 docs commit
- 未推送、未部署、未改後端、未新增資料表、未改 KNIFE 02 契約與生成 Payload

## 1. 前端架構

```mermaid
flowchart TD
  A[漫劇 AssetsStep] --> R[RoleIdentity]
  B[Canvas AssetLibraryPanel] --> R
  C[StudioNodeCard / StoryboardWorkspace] --> N[NodeIdentity]
  D[ProductionPanel] --> P[ProductionIdentity] --> T[TargetIdentity]
  E[短片 StoryboardPage / ImageTextStoryboard / EditorPage] --> T
  N --> R
  N --> T
  R --> X[CharacterIdentityDialog]
  T --> X
  X --> V[CharacterSheetPreview 整圖預覽]
  X --> M[media.ts 生成 / 校驗]
  R & T & X --> S[identityStore 記憶體快取 15 秒]
  S --> API[(KNIFE 02 identity API)]
```

真相只在後端；記憶體快取僅供多處同步顯示，不寫 localStorage。

## 2. 實際 API 接線

```mermaid
flowchart LR
  UI[角色定型對話框] -->|GET / POST propose、lock、bind_canvas、bind_short| I["/api/drama/assets/{id}/identity"]
  UI -->|上傳整圖| U["/api/printfilm-studio/projects/{id}/canvas/assets/upload"]
  UI -->|估價| Q[".../image/estimate"]
  UI -->|生成 t2i| G[".../generations"]
  UI -->|查詢| K[".../tasks/query"]
  UI -->|讀原圖| W[".../media/assets/{id}"]
  UI -->|模型清單| L["/api/media-models"]
  UI -->|角色建立 / 清單| Z["/api/drama/assets"]
```

AI 生成結果讀回後，以原位元組重新上傳為私有素材再 `propose`，因為契約只接受私有母圖。SHA256 由前端重算並與後端紀錄比對，一致才可勾選確認；鎖定與否由後端裁決。

## 3. 檔案

**新增**（`frontend/src/features/character-identity/`）：`CharacterIdentityDialog.tsx`、`CharacterIdentityStatus.tsx`、`CharacterSheetPreview.tsx`、`IdentityScope.tsx`、`identity.ts`、`identityCache.ts`、`identityStore.ts`、`media.ts`、`identity.css`；`frontend/tests/characterIdentity.test.mjs`

其中 `CharacterIdentityDialog.tsx`、`identity.ts`、`media.ts` 與 `api/drama.ts` 的改動，在本次接手時已以未提交草稿存在，本次檢視後沿用並修改。

**修改**：`api/drama.ts`、`PrintfilmStudioPage.tsx`、`AssetLibraryPanel.tsx`、`StudioNodeCard.tsx`、`ProductionPanel.tsx`、`StoryboardWorkspace.tsx`、`AssetsStep.tsx`、`StoryboardPage.tsx`、`ImageTextStoryboard.tsx`、`EditorPage.tsx`、`i18n/scriptConverter.ts`（固定「三視圖」用語，避免被轉成「三檢視」）

## 4. 測試結果

| 項目 | PASS | FAIL | SKIP | Exit |
|---|---|---|---|---|
| 前端 `npm test`（含角色定型 8 項） | 433 | 0 | 0 | 0 |
| `npm run build`（tsc + vite） | – | 0 | – | 0 |
| 後端相關 pytest（6 檔，真實 PostgreSQL 16） | 49 | 0 | 0 | 0 |
| 瀏覽器整合（Chromium） | 31 | 0 | 0 | 0 |
| `git diff --check` | – | 0 | – | 0 |

後端首次執行為 30 passed / 19 errors（Exit 1）：部分 fixture 讀 `DATABASE_URL`，連到未啟動的預設資料庫；改指臨時資料庫後 49 passed。oxlint 無 error，新模組有 1 個 fast-refresh warning。

### 瀏覽器整合方式

真實 Vite 前端 + 真實 FastAPI（`app.main`）+ 臨時 PostgreSQL。**唯一替身是圖片上游**：本機回環 HTTP 服務回傳繪製的三欄 PNG；任務、計費、落地、身份寫入皆為真實後端。瀏覽器腳本為臨時檔，未納入版本庫。

| # | 必測項 | 結果 | 依據 |
|---|---|---|---|
| 1 | 角色建立及定型入口 | PASS | 資產庫實際建立兩個角色；Canvas 僅確認「新增角色」按鈕可見，未點擊建立 |
| 2 | AI 生成及回傳 | PASS | 產出 R1 待確認；另測上游 400 時舊圖與 revision 不變 |
| 3 | 上傳及預覽 | PASS | 後端 SHA256 等於原檔；直向圖被拒；中斷後可重試 |
| 4 | 單張三視圖完整顯示 | PASS | 單一 img、1500×800、比例不變，可縮放 |
| 5 | 重生 | PASS | 新增 R2，R1 雜湊不變 |
| 6 | 確認鎖定 | PASS | 後端 status=LOCKED |
| 7 | Revision 歷史 | PASS | 鎖定 R3 後上傳得 R4，R3 未變 |
| 8 | 舊版本查看 | PASS | R1 原圖可看，無鎖定操作 |
| 9 | 不同角色互不污染 | PASS | 另一角色 revision 仍為 0 |
| 10 | 不同 Look 不互相覆蓋 | PASS | 造型 1 全部資料不變 |
| 11 | 漫劇與 Canvas 共用身份 | PASS | 同一 character_id 與母圖；故事板節點綁定成功 |
| 12 | 短片共用身份 | PASS | 同一 character_id 與 SHA256；編輯器同步顯示 |
| 13 | 未授權拒絕 | PASS | 他人 GET / POST 404，匿名 401，revision 不變 |
| 14 | 並發版本衝突 | PASS | 另一端先鎖定後得 409，停用編輯，刷新後恢復 |
| 15 | 重新整理後狀態保留 | PASS | 漫劇、畫布、短片三處 |

另測：影響引用清單、舊引用標示過期、產線資產綁定、390px 無橫向溢出、Esc 只關閉內層。

測試中發現並修正：素材庫卡片角色名與狀態重疊；產線面板內按 Esc 會連外層一起關閉；捲到下方時看不到失敗提示。

未做瀏覽器驗證：圖文短片頁（`ImageTextStoryboard`）入口、團隊專案唯讀狀態、深色主題。

### 截圖

| | |
|---|---|
| 資產庫入口 ![](images/knife03/01-drama-role-entry.png) | 生成失敗保留舊圖 ![](images/knife03/04-generate-failure-keeps-sheet.png) |
| 舊版本 ![](images/knife03/08-old-revision.png) | 版本衝突 ![](images/knife03/09-conflict.png) |
| Canvas 素材庫 ![](images/knife03/11b-canvas-library-role.png) | 故事板綁定 ![](images/knife03/14-storyboard-bound.png) |
| 畫布節點 ![](images/knife03/15-canvas-node.png) | 短片引用過期 ![](images/knife03/19-short-stale.png) |
| 產線 ![](images/knife03/20-production.png) | 窄螢幕 ![](images/knife03/21-mobile.png) |

## 5. 尚未完成與待 Chief 裁決

以下涉及 KNIFE 02 契約，本刀只記錄，未繞過：

1. **畫布綁定容易過期**：綁定釘住 `document_version`，任何自動儲存（含移動視角）都會使其過期。
2. **漫劇分集鏡頭不能綁定**：契約只有 `bind_canvas` 與 `bind_short`；漫劇目前共用到資產庫與畫布為止。
3. **沒有批次或反查 API**：每個角色各發一次 GET，前端以並發 4、快取 15 秒緩解；角色很多時仍偏慢。
4. **沒有解除綁定指令**。
5. **團隊專案唯讀**：後端要求編輯租約，現有前端租約模組是空實作。
6. **共享畫布的非所有者得 404**，無法查看造型。
7. **後端不回傳圖片尺寸**：畫面尺寸由原圖在前端計算。
8. **產線資產無角色外鍵**：需使用者明確綁定，不以同名猜測。

其他限制：新介面只有中文，英文模式未翻譯；重新整理頁面後，進行中的生成需到生成歷史找回。

## 6. 真實 GPU 尚未驗證

真實模型能否穩定輸出橫向三欄全身圖、人物一致性、生成耗時與顯存、本機引擎租約載入，以及雲端實際扣費，均未驗證。目前只靠使用者目視確認，未實作視覺 QC。

## 7. 測試環境說明

首次啟動隔離後端時，本機環境變數中的 `OPENAI_API_KEY` 曾被匯入臨時資料庫（加密儲存）。已停止、刪庫重建，之後啟動時移除所有憑證變數；檢查該次後端日誌未見對外請求。臨時資料庫於驗收後刪除。

KNIFE 04 未開始，等待核准。
