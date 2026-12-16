# PHASE 00 基線審計 — BASELINE_AUDIT

日期：2026-12-16（Asia/Taipei）｜性質：唯讀審計落盤（Clean-Room，本文件不含任何 ArcReel 原始碼或 ADR 原文）
審計基準樹：`feat/filmprint-autonomous-architecture-upgrade-20261216` @ `e37a6d22f98eadec03f44c58cd8adce504c74a8c`

## 1. 三基線 SHA 與分支關係（本機實查）

| 基線 | SHA | 分支 | 與審計基準關係 |
|---|---|---|---|
| 升級主基準 | `e37a6d22f98eadec03f44c58cd8adce504c74a8c` | `feat/filmprint-character-identity-20261214` | `git ls-remote origin` 回讀同 SHA（本地＝遠端）、worktree status 乾淨 |
| 正式來源樹 | `5861a4f8e9911751b8cb6b5be6fa2950946dd2a1` | `feat/model-library-bootstrap-20261207` | 為 e37a6d22 的祖先（merge-base 即其本身）；e37a6d22 领先 44／落后 0；source 追蹤 origin 落後 10，工作區有 6 筆既有未提交變更（1 改＋5 未追蹤），本審計未觸碰 |
| k15／MCP Phase 1 基準 | `424af3656bd750c4b5930a9f9b711581639efee6` | `fix/knife02-model-evidence-20261212`（k15 worktree） | 為 e37a6d22 的祖先（merge-base 即其本身；e37a6d22 领先 14／落后 0）。MCP Phase 1 平行分支 `feat/filmprint-mcp-phase1-20261216` 自此分出，其協議強化尚未併入本基準（見 ACCEPTANCE_MATRIX G08） |

44 個领先提交主軸（KNIFE 01–04）：`6670c11` 三視圖母版 P0 基線 → `5813828` KNIFE01 接線盤點 → `5b6b8ab` Look 版本化與鎖定 → `051b854` 共用角色定型界面 → `326e2b2` 母版進入請求體並留痕 → `b8bd57f` 分鏡綁定介面 → `e37a6d2` KNIFE04 交付文件。

## 2. 既有核心保護清單（實查，不得破壞）

以下為現行權威邊界，後續升級一律沿用，嚴禁另起平行權威（總綱見 `docs/FILMPRINT_CHARACTER_IDENTITY_AND_PRODUCTION_ROADMAP.md:10`）：

| 保護項 | 真實位置與證據 | 守則 |
|---|---|---|
| 任務權威 TaskRun | `backend/app/models_tasks.py`（TaskRun／TaskEvent）；派發單一入口 `backend/app/printfilm_studio/production_dispatch.py` | 任務狀態唯一真相；遲到/過期輸出拒收（`production_pipeline.py:724,758,772,786,792` STALE_VIDEO_OUTPUT） |
| Scheduler | `backend/app/services/tasks/scheduler.py` | 不新增第二條全域隊列（roadmap §4 P1） |
| GPU Lease | `backend/app/services/gpu_lease.py`；`backend/app/services/engines/service.py:6`「共用同一 GPU Lease Manager」 | 單 GPU 單一持有，卸載確認後才切換 |
| Engine Controller | `backend/app/services/engine_controller.py:192-193`（nvidia-smi 實時 VRAM）、`:456,484`（卸載升級程序樹強殺釋放 VRAM） | 串行調度與 VRAM 遙測唯一來源 |
| Character Identity 單一寫入 | `backend/app/services/drama/character_identity.py:1`「Only this service writes protected metadata」 | 角色身份只由此服務寫入；Canvas 只存綁定與快照 |
| Reference Manifest | `backend/app/services/drama/reference_resolver.py:193-203`（attach 寫入 `identity_references` 並丟棄客戶端同名字段）、`:169-190`（verify 漂移拒絕） | 任務建立時固定清單，執行前覆核；短效簽名 URL 不落庫（`identity_reference_runtime.py:137-140`） |
| Billing 歸屬 | `backend/app/printfilm_studio/production_dispatch.py:163,227,254`（billing_owner_id＝專案擁有者）；`backend/app/services/billing/` 逐次記帳 | 費用歸專案擁有者，不得以操作者/Admin 名義規避 |
| MCP 預設唯讀 | `backend/app/printfilm_studio/mcp_server.py`（`allow_write=False` 預設、initialize `:727`、capabilities `:734`、未知方法 `-32601` `:760`）；路由 `backend/app/api/admin/mcp.py` | 預設唯讀；專案 scope 強制；無 session 的無狀態 Streamable HTTP 子集 |
| 文件版本 CAS | Canvas `document_version`（`character_identity.py:268-272` 驗證）、asset/shot revision 鎖定（`production_pipeline.py:384-408`） | 並發以 expected revision 拒絕，不靜默覆寫 |
| MAIN 與推送紀律 | roadmap `:6,135`（MAIN 禁止改動、禁止 force push、逐刀正常 commit） | 本升級分支獨立演進，禁止 push 至 MAIN |

## 3. 已知邊界（本基線如實狀態）

- 視覺 QC 未實作：`printfilm_studio` 與 `services/drama` 內 `vision` 命中全為 `revision` 子串；現有連戲驗證僅契約層（`continuity_qc.py:118-134` revision 鎖、`:393,424` STALE_ASSET 稽核）。
- sd.cpp 本地影片擎不支援角色參考圖：`identity_reference_runtime.py:44-45`「只支持首尾幀與尾幀，沒有角色參考圖輸入」判 unsupported 並拒絕建單——5090 本地影片路徑目前無法消費母版（見 RISK_REGISTER R-02）。
- 基線測試：MCP 與 Character Identity 測試於本 worktree 實跑結果見 ACCEPTANCE_MATRIX G17（在本文件 commit 前實測回填）。

## 4. 審計方法

全程唯讀：`git rev-parse`／`log`／`ls-remote`／`status`，及對原始碼的定位讀取（檔案路徑與行號皆為 e37a6d22 樹實測）。競品概念僅來自本專案既有路線圖文件對公開 ADR 的引用（roadmap `:105,108,114,118,142`），未接觸 ArcReel 原始碼（潔淨室規範見 LICENSE_REVIEW）。
