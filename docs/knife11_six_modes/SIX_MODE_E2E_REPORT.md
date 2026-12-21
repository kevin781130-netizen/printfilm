# KNIFE 11｜Six Modes E2E 實測報告

重錨：`389cac9532533577578a3f2884f3dde95187f8a0`（KNIFE 10 結案 HEAD）。舊錨過期。

## 6 模式 × 10 步實測（test_k11_six_modes_integration.py，45 tests）
| 模式 | 10 步閉環 | manifest | 證據鏈 | L5 真實可播放影片 |
|---|---|---|---|---|
| motion_comic | ✓ 全 ok | ✓ 完整可追溯 | ✓ verify_chain OK | **GATED NOT RUN / PARTIAL PASS** |
| live_action_drama | ✓ 全 ok | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| music_video | ✓（含 music_lock N/A 欄位除外） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| social_short | ✓（9:16/1:1/16:9 安全框实证） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| talking_head | ✓（music_lock 標 N/A 附理由） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |
| commercial | ✓（brand_lock 守衛实证） | ✓ | ✓ | **GATED NOT RUN / PARTIAL PASS** |

## 关键实证
- **跨模式 K03 資產重用**：同一 `AssetRegistry` 实例注入多模式管線，各模式资产登记＋同 digest 幂等＋pin 阻斷覆写（`ASSET_PINNED_OVERRIDE`）实证。
- **music_video**：改原曲/BPM/音高未获独立人类核准→`MUSIC_LOCK_VIOLATION`（管線层与直接呼叫双实证）；bot 核准→`HUMAN_APPROVAL_REQUIRED`；human 核准→放行。
- **commercial**：改商品/品牌/Logo 未核准→`BRAND_LOCK_VIOLATION`；human 核准→放行。
- **QA P0**：注入 P0→`EXPORT_BLOCKED_BY_QA` 阻斷匯出；證據帳本留 FAIL 且同 HEAD 後續 PASS 不蓋過（K10 语义沿用）。
- **K08 沿用**：`ContinuityEngine.ingest_external_warnings` 直接消费实证（零重造）。
- 空 brief→blocked（不静默通過）；未知 mode→`UNKNOWN_MODE`；Profile 缺欄/非法 workflow/music_lock=False→fail-closed。

## 誠實聲明
L1–L4 為 dry-run/stub（無真實生成）；**L5 真 GPU／實機生成可播放影片一律 `GATED NOT RUN`（PARTIAL PASS），本切片未偽造任何真影片**。
