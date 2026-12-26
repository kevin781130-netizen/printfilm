# KNIFE 11｜驗收矩陣（KNIFE_11_ACCEPTANCE_REPORT）

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`（KNIFE 10 結案 HEAD）。舊錨過期。
**L1–L4 PASS（dry-run/stub 实证）／L5 `GATED NOT RUN`（PARTIAL PASS）**。

## 驗收條件矩陣（K11-CLAUDE-FIX 後）
| # | 條件 | 实证 | 状态 |
|---|---|---|---|
| 1 | 6 模式全数通過 10 步 E2E＋完整可追溯 manifest＋證據鏈 | 6×parametrize E2E；evidence_chain_ok=True；commit_sha 如实 | ✓ |
| 2 | **真實 QA 接入**：未跑 QA 絕不偽造 PASS | 未提供 qa_findings→證據 `NOT_RUN`＋`QA_NOT_RUN` 阻斷匯出；假旗標 inject_p0 已删除；qa_findings 型別嚴格 | ✓ |
| 3 | **K08 真串接**：run() 實際呼叫 ContinuityEngine.run() | P0 連戲警告→真阻斷 `EXPORT_BLOCKED_BY_QA`；P1 依 K10 語義阻斷但如實計入 | ✓ |
| 4 | **commit_sha 呼叫端傳入＋40-hex 嚴格驗證** | 缺漏／非法→`INVALID_COMMIT_SHA`；證據 test_id 依模式與專案區分；绝不寫死 | ✓ |
| 5 | 鎖定守衛封堵（单一 helper） | 裸字串拒止；strip().lower() 正規化（BPM/ bpm /Original_Song/Logo 全命中）；未知元素拒止；approved is True 嚴格；author_id 必填＋自核准拒止 | ✓ |
| 6 | **跨模式 K03 真共用＋跨專案拒止** | 穩定 ID 不嵌 mode_id；冪等不膨脹实证；跨專案→`CROSS_PROJECT_ASSET_FORBIDDEN`；不存在→`ASSET_NOT_FOUND` | ✓ |
| 7 | ModeProfile 缺欄/未知模式 fail-closed | `UNKNOWN_MODE`／TypeError／music_lock=False 全拒 | ✓ |
| 8 | 效能基準計時断言 | 6 模式 E2E < 5.0 s；全套 **221 tests 2.44 s** | ✓ |
| 9 | L5 誠實標註 | generation 步 `GATED NOT RUN`；export `PARTIAL PASS`；未偽造真影片 | ✓ |
| 10 | K01–K10 零触、12 檔全新增 | `git diff --name-status` 全 `A`、0 deletions | ✓ |

## 未驗證（如实）
L5 真 GPU／實機／付費 API `GATED NOT RUN`；production wiring／跨進程信任边界／分散式调度屬后续。交 Solar QA 復驗＋Claude 终審，不自宣放行。
