# FILMPRINT KNIFE 15 Windows 實機驗收

**RC_ONLY**　2026-12-13　分支 fix/knife02-model-evidence-20261212

原工作區 5861a4f8e9911751b8cb6b5be6fa2950946dd2a1 保持原狀。隔離 worktree 基準與最後一次 origin 抓取均為 e92d7fcd2b124676670968b040bd4b42bf41c05c。修復與本報告尚未提交。禁止據此發布。

## 判定依據

真實三庫隔離，API 8000、前台 5173、管理端 5174、Controller 9100、ComfyUI 8188、sd-server 18090。兩個 mock 關閉，scheduler、poller、watchdog 運作。正式 runner 在 sync 停止，未取得 MEDIA_SMOKE_PASS。以下推論由獨立手動流程完成。

LM Studio 動態發現 4 項，第一個文字模型載入失敗，第二個 qwen4-35b-a3b-abliterated-ud 以 27884 ms 回覆 OK。管理端路由保存後重啟仍為 local。未使用雲端。

|任務|模型|PID|基線 MiB|峰值 MiB|卸載後 MiB|載入秒|推論及輪詢秒|卸載秒|
|---|---|---:|---:|---:|---:|---:|---:|---:|
|1|local-comfyui-image:minimax-h3-image|51832|1080|19030|1246|7.67|28.39|1.32|
|2|local-video:sd-cpp-local|23152|1216|23205|1003|1.78|164.70|4.45|
|3|local-comfyui-image:minimax-h3-image|48988|1027|18723|976|15.48|28.53|1.21|
|4|local-video:sd-cpp-local|5860|1146|23100|1072|0.76|134.51|4.13|

兩次實機取樣均觀察到三個圖片權重。影片程序參數四項符合設定。七檔均已計算本機 SHA-256，缺核准來源校驗值。手動卸載均在 30 秒及基線加 512 MiB 內。首次冷啟動超時另記 manual1.json。

影片請求 2 秒 16:9，實際 832×480、24 fps、56 幀、2.339 秒，比例約 1.73。首中尾幀顯示燈塔與移動海浪。任務 2 帶非預期音軌，任務 4 已確認無音軌。MP4 由 FFmpeg 從任務 4 轉製。Chrome 下載原生 WebM 與 PNG 均與原檔一致。播放期間有中止請求，沒有計為完整 E2E 通過。

## 已修復與重驗

- Windows venv 代理 PID 未持有檔案。測試直接啟動基礎解譯器，保留單一 PID 與三檔驗證。
- 通用啟動器沿用私有 UAT 的 300 秒 hook 等待預設，保留使用者覆寫及暫停佇列。
- 圖庫預覽快取缺 CORS 標頭。下載改為 no-store，保留原憑證策略。
- 本機 Studio 明確要求無聲時，在交付雜湊前以 FFmpeg 複製視訊流並移除音軌。
- Runner 支援 WebM DocType 與容器時長，保留全檔解碼、幀數和時長門檻。新增拒絕一般 Matroska 的測試。
- Git 排除私有影片暫存。只在隔離庫移除不受信任的 --mmap 旗標並啟用本機渠道。

## 回歸

Backend 3761、Frontend 422、Admin 80、Windows runner 15，共 4278 通過，13 跳過，0 失敗、0 錯誤。兩套 production build 成功。Backend 14 warnings，另有 runner 設定棄用與建置分塊警告。首次 runner、5173 占用、CORS、音軌與冷啟動失敗保留於本地。KNIFE14 404 不續租已釋放租約通過定向測試。FIX03 真實舊檔已補入隔離測試路徑。

### 跳過明細

LM Studio 已獨立通過，未重複計入。其餘為已停用的獨立團隊功能。

- SKIPPED [1] tests\test_live_local_agent_acceptance.py:46: requires an operator-enabled live LM Studio endpoint
- SKIPPED [1] tests\test_marketplace_drama_publish.py:151: 独立团队协作已于 efbafa9 停用（成员关系不再影响发布权限）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:34: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:56: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:112: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:131: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:149: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:184: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_drama_integration.py:209: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_tasks.py:16: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [1] tests\test_team_tasks.py:156: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py
- SKIPPED [2] tests\test_team_tasks.py:267: 独立团队协作已于 efbafa9 停用（/api/teams 返回 410、成员不可代发任务、无团队钱包与编辑锁）；现行边界见 tests/test_team_retirement_contract.py

## 封版矩陣

|Gate|狀態|依據|
|---|---|---|
|G01|PASS|Git 同步與祖先核對|
|G02|PASS|Windows RTX 5090、Python、Node、PostgreSQL、FFmpeg|
|G03|PASS|真實服務、管理員認證、preflight READY|
|G04|PASS|Frontend production build|
|G05|PASS|Admin production build|
|G06|BLOCKED|360 處靜態匹配無錯配，22 處動態呼叫與 3 個按鈕未完整驗證|
|G07|PASS|本機 LM Studio 文字回覆及 Agent 工具迴圈|
|G08|PASS|Provider 列出四個 ID，Studio 取得三個文字模型|
|G09|BLOCKED|核准模型包同步回傳 DISABLED|
|G10|BLOCKED|COLD_DOWNLOAD_UNVERIFIED，快取路徑亦未驗證|
|G11|BLOCKED|七檔完整 SHA-256 未能比對核准清單|
|G12|BLOCKED|缺核准包及 AUTO_IMAGE_BINDINGS|
|G13|PASS|手動 H3 2048×2048 圖片兩張|
|G14|PASS|H3 本地影片，修復後交付無音軌 WebM|
|G15|PASS|兩次 ComfyUI 三檔開啟或映射，sd-server 四項啟動路徑|
|G16|PASS|四輪載入租約成功，結束時 active 為零|
|G17|BLOCKED|手動卸載四輪達標，無人介入的自動交接仍未驗證|
|G18|PASS|IMAGE → VIDEO → IMAGE 實機順序完成，透過管理 API 卸載|
|G19|PASS|PNG、WebM 和轉製 MP4 全檔解碼|
|G20|PASS|Chrome 顯示、播放、下載與雜湊核對|
|G21|BLOCKED|完整瀏覽器生成、自動選模和專案匯出未走完|
|G22|BLOCKED|KNIFE14 定向回歸通過，未完成全套真實故障注入|
|G23|PASS|重啟後重新讀取任務成果及本機路由|
|G24|PASS|完整回歸零失敗，另跑真實 Agent|
|G25|BLOCKED|仍有封版阻塞，無法確認所有 P0/P1 已排除|
|G26|PASS|Git 差異檢查及敏感檔隔離，未推送|

## 恢復條件

提供已核准 MODEL_SYNC_CATALOG、MODEL_SYNC_HOSTS、授權範圍和安裝根目錄，完成冷下載、快取、正式雜湊與 QC 綁定，再驗完整自動流程。未接入之外部 LLM 不列入 GPU 自動交接。證據目錄為 .work/release-certification/KNIFE15-20261213-062114。
