# KNIFE 05 本機模型管理

## 啟用同步

設定後端環境變數。預設不啟動下載，不卸載已完成推論的引擎。

- MODEL_PACK_ROOTS 為目錄路徑 JSON 陣列。第一個目錄須已存在、可寫、由管理者控制，且本身不是模型包。
- MODEL_SYNC_CATALOG 指向管理者維護的 UTF-8 JSON 檔。每個項目包含既有 modelpack.json 內容與各元件的 HTTPS 位置、精確位元組數和 SHA-256。
- MODEL_SYNC_HOSTS 為允許的完整主機名稱 JSON 陣列，重新導向的目標也須許可。使用公開免登入檔案。
- MODEL_SYNC_ON_STARTUP=true 於服務啟動後背景執行一次。管理者也能 POST /api/admin/engines/model-packs/sync 立即同步。同步操作可能超過 HTTP 用戶端逾時，請查模型中心或服務紀錄。沒有對任意公開網站搜尋或自行接受授權條款。
- GPU_UNLOAD_ON_SUCCESS=true 讓受租約管理的本機圖片與影片在成功後呼叫卸載。卸載結果不確定時將駐留狀態標成 UNKNOWN，下一次取得租約重新載入。外部 LM Studio 程序不受此開關控制。圖片自動選模要求引擎在線，若已卸載須先恢復服務。

以下為格式示例，網址、檔案大小和雜湊必須換成已核實的發布資訊。

```json
[{"manifest":{"schema_version":1,"id":"demo","version":"1","name":"Demo","family":"demo","architecture":"localai.diffusers","capabilities":["image"],"components":[{"id":"weights","kind":"weights","path":"weights/model.safetensors"}]},"files":{"weights":{"url":"https://models.example/model.safetensors","bytes":3,"sha256":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}}}]
```

同 ID 既有資料不覆寫。網路傳輸中斷最多嘗試三次，從頭重抓。通過檢查後整個目錄發布，重新整理模型中心即可查看。DISCOVERED 代表已有架構適配器，ADAPTER_REQUIRED 代表僅完成收錄。實際推論另需設定引擎、工作流與驗收綁定。既有圖片選模流程見 KNIFE03_AUTO_IMAGE.md。

## 選模與驗收

影片限定前端目前可用且符合參考素材限制的候選，依有效估價取最低，零費用時選第一個成功者。音訊依路由設定優先選擇預設模型，不探測供應商即時健康。兩者沿用目前運算來源，可能包含雲端。選擇後可更換模型，送出時仍採既有估價、派發與計費。

測試採模擬 HTTP、GPU hooks 和報價，未完成實際大檔下載、Windows、PostgreSQL、瀏覽器或 RTX 5090 驗收。不得據此封版。

## KNIFE 09 中斷恢復與圖片選模

連線中斷時每個元件最多嘗試三次。下次手動同步或啟動同步可重用第一個模型根目錄內的 .sync-*.part。來源支援 HTTP Range 時從已保存位元組接續，回傳完整 200 時重新下載。回傳區段不符會停止該包。每次仍核對完整大小與 SHA-256，所有元件通過才發佈。變更清單後不再使用的暫存檔會占用磁碟，可在確認同步已停止後清理。

管理頁顯示 DISCOVERED 代表檔案與介面卡可辨識。ADAPTER_REQUIRED 代表仍缺程式支援。同步不自動執行新權重或開啟未核准的引擎。MiniMax H3 圖片模型須按 KNIFE03_AUTO_IMAGE.md 完成本機工作流、推論及規格綁定。Studio 只向本機圖片選模送出無 LoRA 的文生圖或單張參考圖。變更規格後須重新選模，派發時再次核對模型包、工作流、實測證據與可用顯存。
