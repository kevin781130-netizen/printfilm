# KNIFE 14 · Windows RTX 5090 圖片及影片驗收

限獨占 GPU 的隔離 UAT，空白任務佇列，Python 3.10+，PowerShell 5.1 可查詢 Win32_Process，PATH 上有 ffmpeg 與 ffprobe。需要本機 API 8000、Controller 9100、真實供應器與健康的任務服務。暫停佇列的啟動器會得到 BLOCKED。勿為測試啟動舊資料庫的待辦任務。

驗收用 Python 需安裝 psutil。在專案根目錄執行 `python -m pip install -r scripts/requirements-5090.txt`。若有 backend\.venv，請將 python 改為 `backend\.venv\Scripts\python.exe`，與批次檔使用相同環境。

先依 KNIFE05 配好核准的模型包清單、來源和根目錄，依 KNIFE03 配好已驗收的 t2i、2K、1:1、單張綁定。管理端套用及選定由 Controller 管理的 H3 ComfyUI 圖片與 sd.cpp 影片設定檔。模型元件使用本機絕對路徑。每組權重須能唯一匹配同一核准包。僅驗收本機 /static/ 輸出。

雙擊 VERIFY_5090.bat，輸入隔離環境的管理員信箱和密碼。同步可能下載大型檔案，接著依序建立圖片及兩秒影片任務，可能消耗測試帳戶點數。結果寫到 .work/5090/。installed=false 表示已存在並重新驗證。清單含 ADAPTER_REQUIRED 時保守阻擋。若逾時或狀態不明，先在管理端查任務與租約，再決定是否手動卸載。

MEDIA_SMOKE_PASS 要求兩輪均通過設定檔元件 SHA-256、載入、同模型任務、首個輸出全檔解碼、卸載與顯存檢查。載入後或推論期間取樣的顯存須高於基線，卸載後約 30 秒容許比基線多 512 MiB。sampled_peak_mib 是觀測值。影片另比對執行中程序四項權重參數。

圖片測試要求自動選模綁定與模型包一致。取得任務編號後，觀察器只查詢 Controller 回報的 ComfyUI 程序。runtime_files.observed 必須記錄 unet、text_encoder、image_vae 三者的開檔或記憶體映射，並在成功後重算檔案 SHA-256。這能證明該程序曾持有對應檔案，無法直接證明 GPU 內的權重內容。短暫開檔、權限不足、快取或子程序載入可能造成觀察不足。此時會回報 BLOCKED，不能當作通過。

管理端的圖片推論按鈕僅用於測試自動選模和預覽。它不會執行 Windows 檔案觀察或完整解碼驗收。封版前需保留實機 JSON，並人工檢視生成結果。
