# MCP_SECURITY_TEST_REPORT｜KNIFE 09 安全閘門實測報告

- 切片：FILMPRINT-K09-C-INTEGRATE（W1130）。base 重錨 `7e22d3d29ea2cf4ace5184033248f5b515f8b380`。
- 測試環境：L1–L4 純 CPU（專案 venv，`-B -p no:cacheprovider`）；**L5 真 DS Bot／GPU／實網：GATED NOT RUN**。
- 測試數據：`D:\AI\tmp\k09_c_test.cmd` 六檔回歸 **144 passed／0 failed／exit 0**（K09 三檔＋K08 三檔；首跑全绿）。

## 1. 實測安全閘門項目（負向实证齐备）

| 閘門 | 實測行为 | 测试实证 |
|---|---|---|
| 穩定 Object ID | 非 `proj_/ep_/scene_/shot_/asset_/cut_` 結構→`TARGET_ID_INVALID` | K09-A 参数化测试 |
| 模糊定位禁按（**F-1 遞迴**） | `x`/`y`/`click_coords`/`fuzzy_name`/`fuzzy_name_match`/`target_name`/`target_fuzzy` **任意巢狀層級**（dict/list 深巢）→`FUZZY_OR_COORDINATE_TARGET_FORBIDDEN` | `test_nested_forbidden_keys_rejected` 4 变体 |
| 6 級權限 | 預設 READ；越權→403 `PERMISSION_DENIED`；未知 operation→`UNKNOWN_OPERATION`（-32602） | K09-A 成对测试 |
| 破壞性核准 | DELETE/ADMIN 缺 `human_approval_token`→`DESTRUCTIVE_APPROVAL_REQUIRED` | K09-A＋整合测试 |
| 路徑白名單（**O-1**） | `..` 穿越／UNC `\\`//`／**凡含 `:`（drive-relative／ADS，含 allowed_roots 下）**→`PATH_NOT_ALLOWED` | `test_drive_relative_path_rejected`＋K09-A O-1 更新 |
| 憑證脱敏（**F-2 正規化**） | `apiKey`/`api-key`/`Api_Key`/`API_KEY`/`Authorization`/`auth-token`/`UserPassword`（key 移除 `_`-空白後 lower 比對）→100% `***REDACTED***`；巢狀遞迴；敏感值不進輸出 | `test_sensitive_key_variants_redacted` 8 变体＋`test_nested_redaction` |
| 冪等帳本 | 同 id 同 payload→replay 無副作用；同 id 異 payload→409 `IDEMPOTENCY_KEY_REUSED`；失敗不寫快取 | K09-A＋整合测试 |
| 樂觀併發 | `expected_revision` 不符→409 `REVISION_CONFLICT`；成功→revision +1 | K09-A 测试 |
| project scope | scope 越界→403 `PROJECT_SCOPE_VIOLATION` | K09-A 测试 |
| DAG（K09-B） | 循環→`CYCLE_DETECTED`、缺依賴→`MISSING_DEPENDENCY`；依赖存在性＋無循環於 `from_json` 严格复验（**F-2**） | `test_from_json_missing_dependency_and_cycle` |
| 原子認領 | 有效 lease 内第二 worker→`ALREADY_CLAIMED`（絕不重複生成）；過期 lease 接手 token 遞增；舊 token→`STALE_FENCING_TOKEN`；**lease/max_retries 型別嚴格化（bool/NaN/inf/負→拒）**（**F-1**） | K09-B＋整合测试 |
| 人工核准邊界 | bot/agent 代核准→`BOT_APPROVAL_FORBIDDEN`；自核准（**casefold 大小寫不敏感**，O-2）→`SELF_APPROVAL_FORBIDDEN`；未核准放行→`APPROVAL_REQUIRED` | `test_self_approval_casefold`＋整合测试 |
| 恢復（O-1） | 過期 running→`claimable` 且**清 worker_id**；已完成任務不重跑 | `test_recovery_clears_worker_id`＋整合测试 |

## 2. 憑證 0 洩漏

- 全測試以假 key（`sk-secret-value-123` 等测试常數）；脱敏後输出与稽核日誌皆 `***REDACTED***`；`str(result)` 不含敏感值明文（断言实证）。
- VERA credential_leak_scan hits=0（见 `k09_c_vera.json`）。

## 3. 未驗證（如實）

1. **L5 真 DS Bot／GPU／實網派發：GATED NOT RUN**；未發網路呼叫、未啟動 GPU、零新第三方依賴。
2. MCP transport 接線（與 `mcp_server.py` 熱區整合——本切片零修改）、production executor、跨行程分散式锁：属后续切片。
3. 变异测试未跑。