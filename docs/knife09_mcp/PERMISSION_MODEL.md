# PERMISSION_MODEL｜KNIFE 09-A 六級權限矩陣與伺服器側強制

- base 重錨 `7e22d3d2…`；舊錨 `e00ff9e2…` 過期。L5 真 DS Bot／GPU `GATED NOT RUN`。

## 1. 六級權限（伺服器側強制；預設僅 READ）

| 級 | 序 | 含義 | 對應既有 mcp_server RISK_LEVELS |
|---|---:|---|---|
| READ | 0 | 唯讀查詢（狀態／QC／continuity audit） | READ_ONLY |
| WRITE | 1 | 草稿／資產中繼資料寫入（不生成、不渲染） | EDIT |
| GENERATE | 2 | 生成派發（影像／影片／turnaround——實際 GPU 属 L5 GATED） | GENERATE |
| RENDER | 3 | 成片合成／預覽輸出 | GENERATE |
| DELETE | 4 | 破壞性（取消影片／刪除資產）——**強制獨立 human_approval_token** | DESTRUCTIVE |
| ADMIN | 5 | 管理員（專案重置／憑證輪替）——**強制獨立 human_approval_token** | ADMIN |

權限階層單調：`READ < WRITE < GENERATE < RENDER < DELETE < ADMIN`；低階持高階 op→403 `PERMISSION_DENIED`。未知 level→`INVALID_PERMISSION_LEVEL`。

## 2. Operation × 最低權限矩陣（設計切片子集；名称對齐既有 MCP 工具）

| Operation | 最低權限 | 備註 |
|---|---|---|
| discover_models／get_production_status／production_get_task_status／audit_continuity／longstory_status／drama_get_turnaround_status／timeline_get_cut／timeline_list_cuts／get_phase_estimate／mv_audio_timeline_plan | READ | FP-2／W2473 S2 唯讀新增；輸出過濾本機路徑（image_paths 僅檔名） |
| production_upsert_asset／production_create_shot／timeline_add_clip／memory_upsert_character_bible／drama_update_script／longstory_upload_ref | WRITE | |
| production_render_previs_3d／production_dispatch_video／longstory_generate／drama_request_character_turnaround | GENERATE | 實際 GPU 派發属 L5 GATED |
| production_compose_video／assembly_render／export_preview_board | RENDER | |
| production_cancel_video／delete_asset | DELETE | **＋human_approval_token** |
| admin_reset_project／admin_rotate_credentials | ADMIN | **＋human_approval_token** |

未列冊 operation→`UNKNOWN_OPERATION`（JSON-RPC **-32602**）。完整 42+ 工具對照属 production wiring 切片。

## 3. 破壞性操作核准規則

- DELETE/ADMIN 級 operation 之 `authorization.human_approval_token` 必須為非空字串（獨立核准——**不得由命令本身或 Bot 代發**；用戶是唯一核准者）。
- 缺漏／偽造→403 `DESTRUCTIVE_APPROVAL_REQUIRED`（fail-closed）。
- token 值為憑證：稽核輸出必 `***REDACTED***`（含 `human_approval_token`——key 含 token 片段即脱敏）。

## 4. 憑證遮蔽規則

- 敏感 key 片段（不分大小寫）：`token`／`secret`／`api_key`／`password`／`Authorization`／`bearer`／`credential`——key **含**片段即命中（涵盖 `API_KEY`／`Password`／`human_approval_token` 等變体）。
- 命中值→`***REDACTED***`；遞迴（dict/list 逐層）；**稽核日誌／命令輸出绝不含敏感值明文**。

## 5. 其他伺服器側閘門（與權限協同）

- 穩定 Object ID＋禁模糊定位（`FUZZY_OR_COORDINATE_TARGET_FORBIDDEN`）。
- 路徑白名单（`PATH_NOT_ALLOWED`：`..` 穿越／絕對路徑逃逸／UNC（`\\` 或 `//` 開頭）／非白名單副檔名）。
- 樂觀併發（`REVISION_CONFLICT` 409）；冪等帳本（replay 無副作用／異 payload 409／失敗不寫快取）。
- project scope（`PROJECT_SCOPE_VIOLATION` 403）。