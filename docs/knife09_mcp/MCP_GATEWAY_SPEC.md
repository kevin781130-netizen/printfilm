# MCP_GATEWAY_SPEC｜KNIFE 09 第一切片：MCP Gateway Command Security

- 切片：FILMPRINT-K09-A-COMMAND-SECURITY（W1122）。
- **base 重錨**：`7e22d3d29ea2cf4ace5184033248f5b515f8b380`（KNIFE 08 結案 HEAD）。
- **舊規劃錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 不再作為本切片基準。
- **分層測試**：L1–L4＝純 CPU（本切片已實跑全綠）；**L5 真 DS Bot／GPU 一律 `GATED NOT RUN`**（需用戶核准＋實機環境）。
- 零新增第三方依賴（純 stdlib）。**不修改熱區** `mcp_server.py`／`production_routes.py`（僅唯讀沿用其語彙）。

## 1. 範圍與非範圍

- **範圍**：`DirectorCommand` 9 欄契約、穩定 Object ID 強制、6 級權限模型（伺服器側強制）、安全閘門（路徑白名单／憑證脱敏／樂觀併發／冪等帳本／project scope）。
- **非範圍**：MCP transport 本體（`mcp_server.py` 熱區不改）、production executor wiring、DS Bot 實機派發（L5 GATED）、UI。

## 2. 既有模組沿用（唯讀、未修改、不重做）

| 模組 | 沿用 |
|---|---|
| `director_core/revisions.py`（K01-C） | `expected_revision` 樂觀併發、`REVISION_CONFLICT`（409）、`IMMUTABLE_KEYS`、「物件 ID 永遠不變」穩定 ID 哲學 |
| `printfilm_studio/mcp_server.py`（既有 42+ 工具） | `_TOOL_RISK_LEVELS` 語彙（READ_ONLY/EDIT/GENERATE/DESTRUCTIVE/ADMIN）→ `RISK_LEVEL_MAPPING` 對應 6 級權限；operation registry 名稱為既有工具語彙之子集 |
| K03（`character_slot_model`/`reference_bundle`/`asset_registry`）、K07（model_gateway）、K08（continuity_engine） | 零触碰；K09 為独立命令安全層 |

## 3. Operation Registry（設計切片子集；名称對齐既有 MCP 工具）

READ：discover_models／get_production_status／production_get_task_status／audit_continuity／longstory_status／drama_get_turnaround_status／timeline_get_cut／timeline_list_cuts／get_phase_estimate／mv_audio_timeline_plan（FP-2／W2473 S2）；WRITE：production_upsert_asset／production_create_shot／timeline_add_clip／memory_upsert_character_bible／drama_update_script／longstory_upload_ref；GENERATE：production_render_previs_3d／production_dispatch_video／longstory_generate／drama_request_character_turnaround；RENDER：production_compose_video／assembly_render／export_preview_board；DELETE：production_cancel_video／delete_asset；ADMIN：admin_reset_project／admin_rotate_credentials。**未列冊→`UNKNOWN_OPERATION`（JSON-RPC -32602）**。完整矩陣見 PERMISSION_MODEL.md。

## 4. 安全閘門（fail-closed；實作於 `mcp_command/contract.py`）

1. **穩定 Object ID**：`^(proj|ep|scene|shot|asset|cut)_[A-Za-z0-9][A-Za-z0-9_.-]*$`；parameters 禁按 `x`/`y`/`click_coords`/`fuzzy_name`/`fuzzy_name_match`/`target_name`/`target_fuzzy`→`FUZZY_OR_COORDINATE_TARGET_FORBIDDEN`。**嚴禁名稱模糊匹配／UI 座標定位關鍵資產**。
2. **6 級權限**：READ＜WRITE＜GENERATE＜RENDER＜DELETE＜ADMIN；預設僅 READ；越權→403 `PERMISSION_DENIED`。DELETE/ADMIN 級 operation 強制獨立 `human_approval_token`→缺漏/偽造 403 `DESTRUCTIVE_APPROVAL_REQUIRED`。
3. **路徑白名单**：拒 `..` 穿越、絕對路徑逃逸（须位於 allowed_roots）、UNC（`\\`／`//` 開頭）、非白名單副檔名→`PATH_NOT_ALLOWED`。
4. **憑證脱敏**：key（不分大小寫）含 token/secret/api_key/password/Authorization/bearer/credential 片段→輸出／稽核必 `***REDACTED***`，**绝不進稽核日誌**。
5. **樂觀併發**：`expected_revision` 不符→409 `REVISION_CONFLICT`（K01-C 語彙）。
6. **冪等帳本**：同 command_id 同 payload→`replayed=True` 無副作用；同 id 異 payload→409 `IDEMPOTENCY_KEY_REUSED`；**失敗命令不寫入快取**。
7. **project scope**：`scope_project` 與 gateway project_id 不符→403 `PROJECT_SCOPE_VIOLATION`。

## 5. 未驗證（如實）

1. L5 真 DS Bot／GPU／實網派發：`GATED NOT RUN`。
2. MCP transport 接線（gateway 與 `mcp_server.py` 熱區整合）、production executor、UI 審批流：属后续切片。
3. operation registry 為設計切片子集（完整 42+ 工具對照属 wiring 切片）。