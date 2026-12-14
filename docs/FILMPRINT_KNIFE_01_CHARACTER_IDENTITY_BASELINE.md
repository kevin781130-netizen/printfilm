# KNIFE 01 角色定型接線基線｜2026-12-14

僅盤點與定向回歸。分支 feat/filmprint-character-identity-20261214，測試 HEAD 6670c11fe97a949bce3052b6adfe4dbee85b9377 相對 ea7aa54e937fc8119ff98b16457837402268c257 僅多兩次企劃文件提交。未納入另一測試副本的未提交修復。下文後端相對 backend/app，前端相對 frontend/src，行號固定於測試 HEAD。所有 payload 均為程式碼組裝證據，無真實 Provider 收件回執。

## 身份與寫入邊界

|路徑|可證實的關聯|不能推論的關聯|
|---|---|---|
|models_drama.py:63,116,141,158|DramaAsset.id 以 project_id 隔離，type、asset_type、url、cover、params 描述資產。DramaAssetEpisode 是集數成員，DramaEpisodeFragment.id 經 DramaFragmentAssetRef.fragment_id → asset_id 指向資產|同集、同名、同 URL 不等於同一造型|
|models_printfilm_studio.py:14、printfilm_studio/canvas/service.py:25–71|CanvasDocument.document 內 node.data.assetId 正整數核對同專案 DramaAsset，save 用 expected_version 比對 document_version，衝突 409。legacy_migration.py:125 還原 assetId、mediaUrl|referenceAssetNode.ts 的邊與 URL/cover 配對僅供 UI 尋找節點|
|printfilm_studio/integration/assets.py:25,138|import_asset 同專案回原物件，跨專案授權後另建 ID 並深複製 params，upload_asset 可為 material。generation_routes.py:94 產物 params 有 studio_task_id、output_index，workflow.py:319 由 asset_id 回填 assetId|複製 params 可能把未來的鎖或他案授權一併帶走|
|printfilm_studio/production_pipeline.py:247–365|upsert_asset 使用字串 aid，document.production.assets[aid]，節點 asset:{aid} 寫 productionAssetId、assetRevision。confirm_asset 後 create_storyboard_shot 固定 asset_ids、asset_revisions，改版使下游過期|沒有證實 aid → DramaAsset.id 外鍵。history 僅存 revision、URL、prompt、時間，無法還原完整母圖證據|
|models.py:99–155|短片 Project.template_id、ref_image_url 與 Shot 使用自己的專案和鏡頭鍵|未證實能對應 DramaAsset，禁止靠整數相等自動合併|

## Studio 三條不同入口

1. features/printfilm-studio/canvas/AssetLibraryPanel.tsx → referenceAssetNode.ts → generationReferences.ts:14–33 → Studio API → POST /api/printfilm-studio/projects/{project_id}/generations。integration/generation_routes.py:67 掛 admit_generation 和 api/tools.py:139 run_tool，validate_reference_mode、reference_params 核對 references、上傳 files 和專案，再交 enqueue_generation。T2V 不附圖，I2V 一張 first_frame，首尾幀兩張，全能參考按各類和總數限制（前端總數後備值 12，不代表每個模型可收 12 張）。
2. Agent 的 agent/story_references.py:5 shot_references 限劇本和場景。integration/media.py:create_media_task → generation_inputs.py:14–198 story_asset_prompt、story_video_inputs、video_character_nodes、character_voice_references、fixed_video_frame_nodes、prepare_inputs。連線節點 assetId、voiceReferenceAssetId、故事 URL/cover 配對與固定幀 ID 依策略 studio_reference_limit 組 file_index 和 first_frame、last_frame 或 reference_{kind}。角色存在於劇本不保證每人已送圖。
3. production/ProductionPanel.tsx → productionController、productionModel、productionApi、productionClient。MCP mcp_server.py:611,629 寫資產和分鏡，production_pipeline.py:527 render_previs_3d。POST /api/printfilm-studio/projects/{project_id}/production/shots/{shot_id}/video → production_routes.py:51 → production_dispatch.py:106 dispatch_production_video 核對權限與重放。prepare_video_generation:615–689 以 media_url 而非 reference_slots 組 [previs.artifact_url, *ref_images][:strategy.max_reference_images]，驗證前可能截斷。**派發端 :193–219 實際只傳 tool_id=v2v、files=[previs_file]**。params 含 model_id、duration、resolution、ratio、generate_audio 和 production 的專案、鏡頭、previs_sha256、storyboard_revision、操作者與重試資訊。沒有依規劃逐一傳入角色。預演檔亦不保證為人審定稿幀。

共用 services/studio_generation.py:98–129 寫 ToolRun.params.file_paths，未設定 video_mode 時 files 轉 payload.reference_images，create_task 建 domain=studio、task_type=tool_{kind}，platform_task_id 對 TaskRun.id。execute_generation → studio_tools → ark，poll_generation_video 輪詢。services/production_writeback.py:134,266 → production_pipeline.record_video_output:708 檢查晚到及過期，呼叫 evaluate_shot_qc。一般工具產物不能假定走過製片 QC。

continuity_qc.py:87,118 configure_character_nine_slots 更新模板與槽位但未遞增 revision，lock_character_revision 記 production.character_revision_locks，可引用歷史版。app 內未找到兩者直接呼叫點。:257,379,458–541 probe_media_file、audit_project_continuity、evaluate_shot_qc 檢查引用、版本及媒體解碼。結構通過仍可能變臉，visual_identity 應獨立記 NOT_RUN，不能補填 PASS。

## 漫劇與短片

- 漫劇 pages/drama/AssetsStep.tsx → EpisodeEditReferenceStrip.tsx、EpisodeEditPage.tsx → api/drama.ts:474 saveFragments POST /api/drama/episodes/{episodeId}/fragments 傳 asset_ids。api/drama/episodes.py:575–607 filter_valid_project_asset_ids、replace_fragment_asset_refs 更新關聯。services/drama/asset_reference_views.py:16,41 清理 params 並產生可用視圖。POST 同集 /generate → generate_episode:675,772 → TaskRun fragment_video。services/drama/jobs.py:1189 submit_fragment_video_task → generation.py:1448,1502 build_fragment_ref_payloads、prepare_fragment_video_for_submit 讀圖與聲音，build_seedance_reference_catalog 組多模態 content，缺圖路徑先 gen_image 再 I2V。:1685 submit_prepared_fragment_video → ArkGateway.gen_video_seedance_body 或 gen_video_i2v。jobs.py:1532 poll_fragment_video_task → :1660 save_video_assets_from_result，episodes.py:638 切換版本。未見 Look 快照與獨立身份 QC。
- 短片 pages/studio/CreateProjectPage.tsx、StoryboardPage.tsx、EditorPage.tsx → api.ts → api/projects.py:299,612 POST /api/projects、專案生成 create_task(project_pipeline)，:1060,1091 /{id}/shots/{shot_id}/regen-image 或 regen-video → _create_kepu_task(shot_regen_image 或 shot_regen_video)。services/kepu_image_references.py:45–109 project_image_reference_inputs、project_image_references 區分主體和 style_ref_urls 或 preview_cover，依本地與公開 URL 路線解析。kepu_continuity.py 的 image_refs_for_shot、video_image_ref、video_extra_refs_for_shot 處理前鏡。media_models/planning.py:55 _kepu_image_refs 主體加前鏡去重取前二，畫風取一，影片另走 _kepu_video_refs。pipeline.py:948,1014,1048,1138,1586,1654 → ark.gen_image、gen_and_wait_video → Shot 成果。前鏡可能傳播漂移，未見角色逐人比對。

## 模型能力與派發缺口

services/media_models/reference_limits.py:6 reference_limit_settings 取策略與覆寫，planning.py:88,102,251 plan_items、normalize_and_validate、pin_route、prepare_task_media 管規格和路由。ark.py:1205 本地圖片有 reference_images、style_ref_urls，:1917 影片拆首尾與額外參考。local_video_provider.py:392 相容介面有 reference_images，但 :670–706 SdCppVideoAdapter.submit 只映射 init_image、end_image。comfyui/provider.py:253,308 _slot_references、submit 按模板槽位映射。數量上限無法證明模型理解三視圖。

|模式|下一刀之後須驗證的契約|
|---|---|
|T2V|不塞母圖，有強制身份要求則攔截或改走核准流程|
|I2V／首尾幀|一張定稿鏡頭或兩張連續鏡頭，禁止將母圖當幀|
|分鏡生圖／全能參考|每人整張母圖佔一份，按角色及用途保序，模型與 Adapter 版本有實測證據才啟用。缺圖、未知能力、超額或多人對應不明在派發前指出缺口|

後續應對照 UI 預覽、TaskRun 快照、Adapter 出站欄位與 Provider 回執，分別記錄角色、Look revision、用途、媒體版本、SHA256、拒絕原因與 manifest hash。沒有回執不可宣稱已消費。禁止把私有 URL、臉部特徵或憑證寫入一般日誌。

## 最小變更建議與遷移決策（未實作）

- KNIFE 02 先在既有 DramaAsset.params 保護專屬命名空間，由一個 IdentityService 讀寫，穩定 character_id 下多個 look_id、不可變 revision、授權母圖 asset_id、media version、SHA256、layout、來源與審核狀態。僅在有明確專案映射時共用。integration/assets.py、services/drama/asset_reference_views.py 與通用更新、Agent 匯入路徑禁止覆寫鎖或跨專案直接複製。canvas/service.py、production_pipeline.py 僅留綁定與快照。既有授權、編輯鎖、資料列鎖、expected revision、document_version、request_id 同時驗證，衝突返回 409。
- 不做資料表遷移或猜測回填。舊案 LEGACY / NOT_CONFIGURED，保留九槽位。無對應鍵須人工確認。短片與純製片資產未建立授權鏈前不開嚴格派發。若現有 metadata 無法保證原子寫入或唯一性，先交 Chief 審核正式遷移。回滾停用新解析、保留綁定歷史與原成果，換版只標過期。
- KNIFE 03 由 AssetLibraryPanel、AssetsStep、AssetLibraryPage 共用一個對話框，生成或上傳單張正面／左側／右側或正側背合成圖，整圖預覽、重生、人工確認，不裁切。KNIFE 04 由 generation_inputs、production_dispatch、drama/generation、kepu_continuity 共用解析與 planning 預檢，generationReferences 與分鏡預覽同一計畫。KNIFE 05 延伸 continuity_qc、production_writeback、ProductionPanel，保留候選與人工選擇。沒有可靠證據只標 NOT_RUN、BLOCKED 或 REVIEW_REQUIRED。

## 定向回歸證據

Windows PowerShell、Python 3.12.12、PostgreSQL 16 隔離暫存叢集、Node 24.20.0。後端在 backend 執行 python -m pytest -p no:cacheprovider -q -rs --tb=short，以下列 tests/ 下檔案分組。兩組各使用獨立 loopback 暫存叢集，DATABASE_URL 與 E2E_DATABASE_URL 均指向該組，REQUIRE_E2E_INFRA=1，結束即停止暫存實例。前端在 frontend 執行 node --experimental-strip-types --test 加所列 tests/ 檔案。

|組別與檔案|結果與 exit code|暫存日誌 SHA256|
|---|---|---|
|test_uni04_production_pipeline.py、test_uni04_previs_hardening.py、test_uni05_continuity_qc.py、test_uni08_production_dispatch.py、test_uni09_production_recovery.py、test_kepu_image_references.py、test_kepu_continuity.py|144 PASS，65.89s，exit 0|3ae45de9a1220ceeddb52dc1349d5057c444bde5728c13b046471dc7e328cfce|
|test_fragment_asset_limit.py、test_fragment_video_versions.py、test_seedance_i2v_role.py、test_ensure_fragment_assets.py|17 PASS，9.18s，exit 0|008db05f5515fd668ab051a60fcfed22a98ab08471479a1f8181d25d3ea8a396|
|production-controller.test.mjs、production-model.test.mjs、printfilmStudioReferenceAssets.test.mjs、printfilmStudioReferences.test.mjs、generation-references.test.mjs|41 PASS，exit 0|81F3EF87C38B1C16206FEED5A76FB78CE21C1F1380369E34AFDFCA517BA5532A|

合計 202 PASS、0 FAIL、0 SKIP。首輪未接 PostgreSQL 的 104 PASS、40 SKIP 已由第一組完整重跑取代，未重複計數。現有測試含替身，僅證明既有契約。真實 Provider、GPU、視覺判定、瀏覽器與全量封版 NOT_RUN，無真實生成任務 ID、媒體 hash 或身份分數。

## 凍結樣本計畫

ID-01–03 驗舊案、缺圖、損壞、單圖鎖定、重啟、跨專案拒絕、雙工作台競寫、回滾。ID-04 依上表逐模型驗零張、上限、超額一張、雙人、缺失與錯序。ID-05–06 真人及動漫各用授權角色 A、B，每造型一張母圖，A 另備換裝版。每組固定六鏡配對比較舊流程與新流程。

|集／鏡|場景與判讀|
|---|---|
|1/1|A 正面近景，檢查臉、髮與三欄複製|
|1/2|A 側面轉頭，檢查輪廓與重複人物|
|1/3|B 遠景背面，臉不可見時保留不可判定|
|1/4|A、B 同框交錯，逐人追蹤交換與遮擋|
|2/1|A 原造型跨場動作，首中尾及快速轉身抽幀|
|2/2|A 換裝與 B 同框，區分服裝變更與錯人|

事前凍結輸入 hash、prompt、模型與 Adapter 版本、參數及可控 seed，單一 GPU lease 串行。另設異人同衣、同人異衣、身份互換、模糊負例與不可判例，分開校準集和盲評集。記錄每次失敗、位置、信心、誤判與漏判，再訂門檻。ID-07 測晚到、取消、取回、重拍不搶選與 lease 釋放。ID-08 用 Playwright 從上傳至鎖定、預覽、派發、QC、重拍、重開播放下載。ID-09 留全量回歸、建置、遷移、安全與任務證據。所有新門檻均未簽核。
