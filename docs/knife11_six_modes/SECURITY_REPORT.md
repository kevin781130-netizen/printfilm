# KNIFE 11｜安全總結報告

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`。

## 整合安全層（全部沿用既有核心，零重造）
| 層 | 来源 | K11 整合实证（CLAUDE-FIX 後） |
|---|---|---|
| 音樂鎖 | K11 單一守衛 helper | 元素正規化（strip().lower()：`"BPM"`／`" bpm "`／`"Original_Song"` 全命中）；裸字串 changes 拒止；鎖定模式下未知元素→`LOCKED_ELEMENT_UNKNOWN`；`approved is True` 嚴格；**author_id 必填＋核准者不得是作者**（自核准→`SELF_APPROVAL_FORBIDDEN`；bot 角色→`HUMAN_APPROVAL_REQUIRED`）；契約層 `music_lock=True` 硬校验 |
| 品牌鎖 | K11 單一守衛 helper | 同上（`"Logo"`／`"product"`／`"brand"` 命中）；契約層 `brand_lock=True` 硬校验 |
| 鎖定資產 | K03 AssetRegistry | 跨模式真共用（穩定 ID 不嵌 mode_id、冪等不膨脹）；**跨專案引用→`CROSS_PROJECT_ASSET_FORBIDDEN`**；pin 後不同 digest 覆写→`ASSET_PINNED_OVERRIDE` |
| 權限 | K09（既有，零触） | K11 不另造權限层；production wiring 属后续 |
| QA Gate | K10 QaGate/EvidenceStore | **未跑 QA→證據 `NOT_RUN` 阻斷匯出（`QA_NOT_RUN`），绝不偽造 PASS**；真 qa_findings P0→`EXPORT_BLOCKED_BY_QA`；K08 run() 真串接（P0 連戲真阻斷）；commit_sha 呼叫端傳入 40-hex 嚴格驗證；證據 append-only 雜湊鏈；同 HEAD 先 FAIL 後 PASS 不蓋過 |

## 限制（如实）
- `approver_role`／`approver_id` 為呼叫端自填字串——同進程只能防誤用，**非身分驗證**；跨進程信任边界属 production wiring 后续。
- L5 真 GPU／實機／付費 API `GATED NOT RUN`；未啟動任何真實生成。
- 本報告不構成驗收；TR-2＝BLOCKED 状态不变。
