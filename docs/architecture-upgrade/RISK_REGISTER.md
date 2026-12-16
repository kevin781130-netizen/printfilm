# PHASE 00 — RISK_REGISTER（風險登記與緩解）

日期：2026-12-16｜等級尺度：高（可致停工/授權污染/費用失控）／中（延誤或品質缺口）／低（可控維護項）。

| 編號 | 風險 | 等級 | 證據／觸發條件 | 緩解措施 |
|---|---|---|---|---|
| R-01 | 授權污染：誤觸 ArcReel 原碼或衍生移植，AGPL-3.0 copyleft＋§13 網路義務污染 MIT 專案 | 高 | ArcReel 為 AGPL-3.0＋NOTICE（roadmap `:142`)；時間軸/Project Memory 等模組最易「參考實作」越界 | 執行 LICENSE_REVIEW 潔淨室規範：概念層對照、設計先行、接觸申報迴避、第三方授權登記表；任何接觸原碼改派未接觸者 |
| R-02 | H3/ComfyUI 實機權重與 Workflow 缺口：manifest/adapter 存在但實機權重、節點或 workflow 未就緒，KNIFE 06 無法閉環 | 高 | sd.cpp H3 FL2VA manifest（minimax-h3-fl2va.json）宣告 5090 32GB，但本審計未驗實機權重；舊 ComfyUI manifest `:75` 曾宣告 ADAPTER_REQUIRED，與新版驅動文字矛盾（文件漂移） | KNIFE 06 前先做實機就緒盤點（權重 hash、workflow 模板、trusted runtimes 設定）；就緒前標 NOT_RUN，禁止以 Mock PASS 冒充 GPU PASS |
| R-03 | 分支分叉三軌：source（5861a4f，落後 origin 10）、mcp-phase1（自 424af36）、autonomous（自 e37a6d2) | 高 | 424af36 為 e37a6d22 祖先（领先 14)；mcp-phase1 的 P1-B 變更在平行分支，合併順序若反轉會重複衝突 | 定合併順序：先平行分支 rebase 至 e37a6d2 再併入本基準；每次合併跑 G17 基線測試；禁止 force push（roadmap `:135`) |
| R-04 | Admin JWT 安全缺口：Admin 全權 token 寫入 DSH profile 或沿用 query `allow_write` 自述授權 | 高 | 現行入口 `/api/admin/mcp`＋`allow_write` 為 query 自述旗標（mcp.py 路由）；DSH 只能靜態注入 headers（W196) | KNIFE 07 落地 `/api/agent/mcp`＋scoped identity（雜湊儲存、三級 scope、專案綁定、可吊銷）；過渡期 profile 只放 adapter 位址不放權杖本體；agent token 拒絕 admin 非 MCP 路由 |
| R-05 | OOM：5090 32GB 同時常駐多大型模型或未設 `--max-vram` 致爆顯存 | 中 | H3 FL2VA manifest 註記「5090 32 GB 實測需開啟 --max-vram」(minimax-h3-fl2va.json:86,98-109)，min 24GB/rec 32GB 臨界 | 串行原則（ARCHITECTURE_TARGET §3)：單模型常駐、卸載覆核後切換、manifest VRAM 閘門 `VRAM_INSUFFICIENT` 拒硬啟（model_selection_policy.py:87-90) |
| R-06 | 計費失控：Autopilot 自動 retry 變成無上限付費重派 | 高 | retry 為新 task_id 正式派發且計費（production_lifecycle.py:247-303)；現行手動模式 auto_retry 恆 False 尚安全 | KNIFE 09 前置硬限：單鏡 retry 次數上限（現 targeted retake MAX 5 僅其一）、每專案每日預算閘、估價≠實付逐次記帳（billing ledger)、超限停工回報 |
| R-07 | 視覺 QC 誤判：無視覺判決時契約 QC PASS 被當品質 PASS，Autopilot 放行爛鏡 | 高 | 現行 QC 僅契約/媒體探測（continuity_qc.py），roadmap `:16` 明示「仍可能變臉 PASS」 | KNIFE 05 先行：獨立 visual verdict＋NOT_RUN 非 PASS；毛樣本校準閾值，禁單一相似分數定案 |
| R-08 | sd.cpp 本地影片無參考圖輸入：5090 本地 H3 路徑無法消費母版，身份注入在本地斷鏈 | 中 | `identity_reference_runtime.py:44-45` 判 unsupported 拒絕建單；ComfyUI 影片路徑依 workflow 槽位（unverified) | KNIFE 06 驗證時分路徑認定（雲端 supported／本地 unsupported 揭露）；本地身份維持靠 I2V 定稿分鏡圖策略（roadmap `:72`)，不得假稱已注入 |
| R-09 | 上游非冪等＋超時重送：API timeout 誤判失敗後重複購買生成 | 中 | dispatch 以 client_request_id＋STALE 409 防本地重複（production_dispatch.py:181-194,production_lifecycle.py:129)，上游無冪等無解 | 沿用「先取回原任務」紀律（roadmap `:80`)；無法確認時標「不確定」停工，不自動重派（ARCREEL #4 EXTEND) |
| R-10 | 文件漂移：manifest/註解與現行能力矛盾（舊 ComfyUI manifest 仍寫 ADAPTER_REQUIRED) | 低 | `minimax-h3-image-comfyui.json:75` vs 1.1.0 manifest＋`runtimes.py:184` 驅動並存 | KNIFE 06 就緒盤點時同步清理舊 manifest 描述；以 model_state 證據帳本為準，不以檔名/註解定狀態 |
| R-11 | 模型未實跑的假綠：測試環境 provider 未配置（tokens=0）被誤報 PASS | 中 | Phase 4 歷史教訓：隔離 profile llmMs=0 仍可能附帶 PASS（誠實標 UNVERIFIED 為準） | 驗收矩陣強制區分 Mock／真實運行／未測（ACCEPTANCE_MATRIX);G11/G12 未實跑前一律 NOT_RUN |
| R-12 | 雙鎖定分叉：兩套角色鎖（母版 SHA vs 製片 revision）長期並行致真相分歧 | 中 | character_identity（A) 與 continuity_qc.lock_character_revision（B）並存（COMPONENT_OWNERSHIP §2.1) | KNIFE 05 收斂：B 降級只讀視圖，A 為唯一真相；收斂前跨域引用以 A 為準 |
