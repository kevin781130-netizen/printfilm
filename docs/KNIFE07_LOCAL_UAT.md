# KNIFE 07 本機圖片驗收

在已安裝後端依賴、Node.js、frontend 與 admin 套件的環境，先啟用後端 Python 虛擬環境。確認 backend/.env 指向隔離的驗收資料庫，設定 FILMPRINT_ENGINE_CONFIG 為本機 Controller 的 JSON 絕對路徑。不得將憑證與機器設定提交至 Git。

執行 START_PRINTFILM_UAT.bat。有原機 Bash 腳本時維持原流程。缺少腳本時改用 scripts/start_local_uat.py，限本機迴路，依序檢查 9100、8000、5173、5174。前景模式按 Ctrl+C 停止。未提供 Controller token 時會為這次啟動建立隨機 token。背景派發維持暫停，避免重送舊任務。

## MiniMax H3 Image

- 核准清單與檔案校驗依 KNIFE05_MODEL_SYNC.md。使用引擎 Manifest 相同的 minimax-h3.image 架構與 image 能力。其他未登錄架構仍需對應的介面卡。
- DISCOVERED 只確認模型包可辨識。管理員仍需核對元件路徑、工作流、實際引擎、推論與品質證據，依 KNIFE03_AUTO_IMAGE.md 設定 AUTO_IMAGE_BINDINGS。
- 在獨立的生成驗收環境先確認沒有待派發舊任務。python scripts/knife06_preflight.py 會檢查兩種模擬設定、背景派發、Controller 及顯卡。暫停模式預期為 BLOCKED。READY 也不代表已生成。
- 圖片測試用 GPU_UNLOAD_ON_SUCCESS=true 時，交付、檔案檢查與發佈在租約內完成。對照生成前、推論中與釋放後的 nvidia-smi、租約及引擎狀態。租約釋放不等同於顯存回收。
- 本輪以 Linux 隔離 PostgreSQL、空 Controller 設定、模擬圖片服務及小型測試檔驗證。Windows BAT、真實權重、GPU 推論與影片交付後卸載仍待實機驗收。
