# KNIFE FIX-003 — 停用 Presence 與保留專案分享

日期：2026-12-11。結論：**FIX003_PASS（非生成）**。

## 根因與修復邊界

Studio 的 `useCanvasPresence` 原本只要畫布 ready 就建立 `/projects/{id}/presence` WebSocket。
此通道僅交換游標、選取、拖曳等 awareness；Backend RedisRoom 使用 Redis pubsub／TTL，
RedisError 關閉碼為 1013。畫布保存走獨立 HTTP CAS API，文字串流亦是另一條通道。

舊 reconnect delay 雖有 10 秒上限，但嘗試次數無上限，因此出現持續重連訊息。

新增 `collaborationPolicy.ts` 集中本地停用政策，hook 即使被舊呼叫點傳入 enabled=true 也不連線。
disabled overlay 不渲染協作狀態；不影響畫布保存、任務狀態或文字串流。
保留底層歷史通道合約，獨立 connector 加五次 exponential backoff 上限；1013 立即停止，
4401／4403 不重試；close 清除 timer、heartbeat、事件 handler 及 socket。

## UI 與分享契約

組織團隊 API 已退休，但專案分享／邀請／擁有者授權仍有正式 Backend 合約。
本輪將「我參與的／團隊」入口改為「分享給我的／專案分享」，保留合法 `relation=joined`
分類與既有分享權限；不是重新啟用團隊功能。

原路由 `settings?tab=team` 與元件檔名保留相容性，畫面不再將它描述為團隊即時協作。
分享面板仍可查看／管理合法既有分享；實機驗收只讀，未建立邀請或變更成員。
未刪除舊資料、API、擁有者存取控制或獨立功能的 WebSocket。

## 檔案

- 新增 `frontend/src/features/printfilm-studio/collaborationPolicy.ts`。
- 修改同目錄 `collaboration.ts`、`canvas/CollaborationOverlay.tsx`。
- UI 文案與入口：`pages/drama/DramaListPage.tsx`、`pages/SettingsPage.tsx`、
  `CanvasProjectTeams.tsx`、`ProjectSharePanel.tsx`。
- 新增 `frontend/tests/printfilmStudioPresencePolicy.test.mjs`。
- 調整 `frontend/tests/project-directory.test.mjs`，保留 API／權限斷言並改驗證專案分享文案。

## Gate

| 項目 | 結果 |
|---|---|
| 停用 Presence／Redis 不可用不阻擋畫布 | PASS：hook 不建立 socket；Redis 1013 connector 用例立即停止 |
| 有上限重試 | PASS：初次連線加五次重試，之後停止；無無限 retry |
| 刷新／卸載清理 | PASS：hook 掛載、epoch 更新、卸載零連線；原 connector 清理測試通過 |
| 不顯示失效 UI | PASS：實機沒有重連狀態、我參與的或協作文案 |
| 合法分享保留 | PASS：#593 sharing GET 200，連結／擁有者分享控制存在；分類仍使用專案 API |
| 畫布儲存／持久化 | PASS：獨立 UAT #595 經實際 UI 加節點、自動 PUT 保存、刷新讀回 |
| 原有素材保留 | PASS：#593 的讀取雜湊一致；未寫入既有素材或帳號權限 |

實機單一 Headless 工作階段完全沒有 `/presence` WebSocket。
未停止 Redis 服務來製造故障；1013／斷線／重試上限以替身 Socket 測試覆蓋，
停用政策則在真實 Studio 驗證。未關閉其他應用或 Agent。

## 保護既有 UAT 資料與測試收斂

#593 載入圖片後曾嘗試自動保存自然尺寸與版面欄位（width、height、style、mediaLayoutUrl、
naturalWidth、naturalHeight）。護欄全部回絕，未送到 Backend；多次 GET 的原文件雜湊相同。
這是受保護 fixture 的測試限制，沒有把回絕當成保存成功；真正保存／重載 Gate 使用 #595 通過。
#595 是本輪唯一新增專案，保留供使用者檢查，沒有刪除原有資料。

第一次擴充前端回歸遇到 Vite 測試共用快取的 EPERM，並有舊團隊文案斷言需更新；
改以單工執行、更新為新分享契約後，最終 **33 passed / 0 failed**。
沒有刪除快取、終止其他 Agent 或為測試修改無關產品邏輯。

證據在 `.work/real-machine/final-two-knives/`：browser-results.json、frontend-final.log、
browser-first-attempt.json；不提交日誌、截圖或 UAT 內容。
