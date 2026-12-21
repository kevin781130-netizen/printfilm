# KNIFE 11｜Six Modes E2E 實測報告（K11-CLAUDE-FIX 後修訂版）

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`（KNIFE 10 結案 HEAD）。舊錨過期。

## 6 模式 × 10 步實測（test_k11_six_modes_integration.py，66 tests）
| 模式 | 10 步閉環 | manifest | 證據鏈 | L5 真實可播放影片 |
|---|---|---|---|---|
| motion_comic | ✓ 全 ok | ✓ 完整可追溯 | ✓ verify_chain OK | **GATED NOT RUN / PARTIAL PASS** |
| live_action_drama | ✓ 全 ok | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| music_video | ✓（含 music_lock N/A 欄位除外） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| social_short | ✓（9:16/1:1/16:9 安全框实证） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| talking_head | ✓（music_lock 標 N/A 附理由） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| commercial | ✓（brand_lock 守衛实证） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |

## 关键实证（K11-CLAUDE-FIX 後）
- **跨模式 K03 真共用**：共用資產 ID **不嵌 mode_id**（`asset_character_ref` 等穩定 ID）；模式 A 註冊後模式 B 冪等引用同一筆（總筆數不膨脹实证）；brief `asset_refs` 引用既有紀錄实证；**跨專案引用→`CROSS_PROJECT_ASSET_FORBIDDEN`**；不存在→`ASSET_NOT_FOUND`。
- **鎖定守衛（音乐／品牌单一 helper）**：changes 限 list/tuple/set（裸字串 `"bpm"` 拒止）；元素 strip().lower() 正規化（`"BPM"`／`" bpm "`／`"Original_Song"`／`"Logo"` 全命中鎖定）；鎖定模式下未知元素→`LOCKED_ELEMENT_UNKNOWN`；`approved is True` 嚴格（`"false"`／`1`／`"no"` 拒止）；**author_id 必填且核准者不得是作者**（自核准→`SELF_APPROVAL_FORBIDDEN`；bot 角色→`HUMAN_APPROVAL_REQUIRED`）。
- **真實 QA 接入**：`qa_findings` 型別嚴格（非 QaFinding 序列→`INVALID_QA_FINDINGS`）；P0→`EXPORT_BLOCKED_BY_QA`；**未跑 QA（未提供 qa_findings）→證據誠實記 `NOT_RUN` 並阻斷匯出（`QA_NOT_RUN`），绝不回 ok／寫 PASS**；假旗標 `inject_p0` 已删除。
- **K08 真串接**：`run()` 實際呼叫 `ContinuityEngine.run(scene=...)`，連戲警告轉 QaFinding 併入 QaGate——P0 連戲違規真阻斷；P1 依 K10 語義亦阻斷（QA_BELOW_THRESHOLD）但如實計入 continuity_findings。
- **commit_sha**：呼叫端傳入＋40-hex 嚴格驗證（缺漏／非法→`INVALID_COMMIT_SHA`）；證據 test_id 依模式與專案區分；绝不寫死。
- 空 brief→blocked；未知 mode→`UNKNOWN_MODE`；Profile 缺欄／music_lock=False→fail-closed。

## 誠實聲明
L1–L4 為 dry-run/stub（無真實生成）；**L5 真 GPU／實機生成可播放影片一律 `GATED NOT RUN`（PARTIAL PASS），本切片未偽造任何真影片**。
