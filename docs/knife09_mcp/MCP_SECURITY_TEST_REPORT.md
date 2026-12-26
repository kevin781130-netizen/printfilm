# MCP_SECURITY_TEST_REPORT｜KNIFE 09 安全閘門實測報告

- 切片：FILMPRINT-K09-C-INTEGRATE（W1130）；**K09-CLAUDE-FIX 加固（W1137）更新本報告**。base 重錨 `7e22d3d29ea2cf4ace5184033248f5b515f8b380`。
- 測試環境：L1–L4 純 CPU（專案 venv，`-B -p no:cacheprovider`）；**L5 真 DS Bot／GPU／實網：GATED NOT RUN**。
- 測試數據：`<AI_ROOT>/tmp\k09_c_test.cmd` 六檔回歸 **160 passed／0 failed／exit 0**（K09 三檔＋K08 三檔；CLAUDE-FIX 前 144→加固後 160，新增 16 測試函式对应條件 1–7 負向＋正向）。

## 0. K09-CLAUDE-FIX（W1137）加固項目（C1–C8／F-01～F-10 全收）

| 項目 | 加固 | 实证 |
|---|---|---|
| 條件 1 核准前置＋绑定（C1/C2/F-01） | 核准闸在 `gateway.submit` **之前**（未核准零副作用零帳本）；核准綁定 task_id＋command_id；認領者＝預先簽核者→`SELF_APPROVAL_FORBIDDEN`（casefold）；破壞性操作（DELETE/ADMIN）一律需任務核准 | `test_destructive_without_approval_pending_no_side_effects`／`test_pre_self_approval_blocks_claim`／`test_approval_binding_mismatch_stays_pending` |
| 條件 2 原子锁（C3） | WorkflowEngine／CommandSecurityGateway 全狀態讀寫 `threading.RLock` | `test_threaded_claim_atomicity`（Barrier 强制交错 4 執行緒→只 1 成功、token 唯一）／`test_threaded_gateway_ledger_atomicity`（1 fresh＋3 replay、revision 只 +1） |
| 條件 3 伺服器側權限＋簽發憑證（C4/F-01） | `actor_permissions`（預設 READ）決定 granted 等级（请求方自报 level 不採信）；`issue_approval_token` 綁 (task, command, operation)、bot 角色拒簽；project_id 設定時 scope 必填 | `test_server_side_permissions_not_self_declared`／`test_destructive_requires_server_issued_token`／`test_issue_token_unknown_operation` |
| 條件 4 樂觀鎖 fail-closed＋路徑键（C5/C6） | 未登記物件＋非建立操作→`OBJECT_NOT_FOUND`(404)；建立类（create/upsert/production_create_shot）＋expected_revision=0 才放行；路徑闸只检 PATH_PARAM_KEYS（note 等普通值不误挡）；副檔名检查前剝除尾端 `.`/空白 | `test_optimistic_lock_unknown_object_fail_closed`／`test_path_gate_only_checks_path_keys_and_trailing_chars`／`test_path_keys_coverage_and_nested` |
| 條件 5 字串值脱敏＋擴充鍵（C7/F-08） | 敏感鍵補 private/passphrase/connection/dsn/jwt；任意字串值正則脱敏 Bearer／URL 參數憑證／`://user:pass@`；錯誤訊息亦脱敏 | `test_string_value_credential_redaction`／`test_url_param_variants_redacted`／`test_error_message_credentials_redacted` |
| 條件 6 task 绑定＋例外收斂（C8/F-02/F-03） | `command.task_id == task_id` 否则 `TASK_COMMAND_MISMATCH`；submit 任何例外→`fail_task` 收斂（不卡 running）再重抛；帳本鍵綁 (task_id, command_id) | `test_task_command_mismatch`／`test_runtime_exception_fails_task_not_stuck`／`test_ledger_bound_to_task_command` |
| 條件 7 from_json 严格防呆（F-04～F-07/F-09/F-10） | approved/requires_human_approval 严格 bool；max_retries 严格非負 int（1.5/"abc" 拒）；拒重複 task_id；拒 NaN/inf lease；running 須非空 worker | `test_from_json_strict_validation`（11 变体）／`test_from_json_missing_dependency_cycle_duplicate`／`test_from_json_running_without_worker_rejected`／`test_invalid_max_retries_rejected` |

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