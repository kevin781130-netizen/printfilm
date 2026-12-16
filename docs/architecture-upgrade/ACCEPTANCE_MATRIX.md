# PHASE 00 — ACCEPTANCE_MATRIX（G01–G18 驗收標準與初始狀態）

日期：2026-12-16｜基準：e37a6d22。狀態僅允許 PASS／FAIL／BLOCKED／NOT_RUN；`PASS` 須附證據（路徑＋行號或實跑紀錄），Mock 與真實運行分開標示。

| Gate | 驗收標準 | 初始狀態 | 證據／備註 |
|---|---|---|---|
| G01 | Git 基線三方一致（審計基準＝本地＝遠端） | PASS | e37a6d22 本地／`ls-remote` 同 SHA；status 乾淨（BASELINE_AUDIT §1) |
| G02 | Character Identity 鎖定契約：Look revision＋母版 SHA256 釘選＋CAS＋羈絆過期派生 | PASS | `character_identity.py:157-187,332-391`；`tests/test_character_identity.py`（見 G17) |
| G03 | Reference Manifest 任務綁定、發送前覆核、短效簽名不落庫 | PASS | `reference_resolver.py:193-203,169-190`；`identity_reference_runtime.py:137-140` |
| G04 | Provider 能力判定誠實揭露（unsupported 拒絕建單、無靜默降級） | PASS | `identity_reference_runtime.py:29-52,70-80`（含 sd.cpp 不支援揭露） |
| G05 | 視覺 QC 獨立判決（PASS/FAIL/REVIEW_REQUIRED/NOT_RUN/BLOCKED，標模型/信心） | FAIL | 未實作（`vision` grep 全為 revision 子串）；KNIFE 05 |
| G06 | 遲到/過期任務防覆蓋（STALE 家族拒收、歷史保留） | PASS | `production_pipeline.py:724-792`、`production_dispatch.py:180-182` |
| G07 | MCP tools-only 與 DSH 0.3.0-rc.2 協議連通（streamable-http、無 session 容忍、命名空間） | PASS | W196 實查判定；`mcp_server.py:727,734,760`。註：錯誤 HTTP 映射待 KNIFE 07 200 化（見 R-04),tools 路徑不受影響 |
| G08 | MCP Phase 1 強化（instructions/annotations/outputSchema/resources 空列表/Generate Scope) | BLOCKED | 已於平行分支 `feat/filmprint-mcp-phase1-20261216` 實作驗證（9 passed），尚未併入本基準；合併序見 RISK R-03 |
| G09 | Agent Service Identity＋`/api/agent/mcp` 專用入口（廢除 Admin JWT 直寫與 query 自述授權） | FAIL | 現行僅 `/api/admin/mcp`＋JWT＋query `allow_write`；KNIFE 07 |
| G10 | GPU 串行持有與 VRAM 閘門（Lease 唯一權威、卸載覆核、VRAM 拒啟） | PASS | `engine_controller.py:192,456,484,897`；`model_selection_policy.py:87-90`；`engines/service.py:6` |
| G11 | RTX 5090 真實多鏡生成驗收（≥6 鏡、多角色/跨集/盲評） | NOT_RUN | KNIFE 06；無實機證據前不得標 PASS（roadmap ID-06） |
| G12 | H3/ComfyUI 實機權重與 Workflow 就緒（hash＋模板＋trusted runtime) | NOT_RUN | manifest 與驅動存在（`runtimes.py:105,184`），實機就緒未盤點（R-02) |
| G13 | Billing 逐次記帳與擁有者歸屬（估價≠實付） | PASS | `services/billing/`；`production_dispatch.py:254` billing_owner |
| G14 | Autopilot 有界授權（預算/次數/時間硬限、pause/resume/cancel) | FAIL | 未建；現行人工逐階段（`agent/runtime.py:27,33` 停止等待）；KNIFE 09 |
| G15 | 專案封裝匯出/匯入（去密鑰、驗證 schema/hash/路徑/大小、重映射） | FAIL | API 零命中；KNIFE 11 |
| G16 | 非破壞多軌剪輯（具名版本、revision conflict、轉場/字幕/音樂） | FAIL | 僅預覽分段計算（`dramaEpisodeVideoTimeline.ts:34-63`)；KNIFE 12 |
| G17 | 基線測試全綠（MCP＋Character Identity,EXIT=0） | PASS | 2026-12-16 實跑：`13 passed, 9 skipped, 0 failed in 8.70s`，EXIT=0（`E:\FILMPRINT\venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/test_uni06_mcp_server.py tests/test_character_identity.py -q`，cwd=`backend\`；9 skipped 為既有跳過項，如實揭露不計 FAIL) |
| G18 | 授權潔淨室合規（零 ArcReel 原碼、概念層對照、第三方授權登記） | PASS | 本 PHASE 00 八份文件潔淨室撰寫（僅本機路徑行號＋路線圖公開引用）；持續門檻，見 LICENSE_REVIEW |

## 門檻升級規則

- G05 通過為 KNIFE 06 開工前置；G11/G12 通過為 P0 封版前置（roadmap `:133`「P0 未通過不得宣告身份一致性完成」）。
- G08 合併後轉 PASS 並以本基準實跑覆核（不得沿用平行分支結果直接標記）。
- 任一 Gate 由下而上改判須附新 commit SHA 與實跑證據；Mock PASS 不得改判 G11/G12。
