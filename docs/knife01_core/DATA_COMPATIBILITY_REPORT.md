# DATA_COMPATIBILITY_REPORT（KNIFE 01-B）

- 分支 `k01/b-adapters`，Base `107808b1`。採用的 K01-A 版本：`k01/a-contract` @ **`9a24c64`**（骨架；A 工作樹另有未提交的 RED 測試，**未採用**）。
- 實作：`backend/app/director_core/adapters.py`；測試：`backend/tests/director_core/test_adapters.py`（27 項）。
- **驗證等級：PARTIAL。** 本機沒有 PostgreSQL，「真實資料庫資料」未驗證。fixture 皆為依真實欄位定義建立的記憶體物件：舊 `shots`／fragment 用真實 ORM 類別（`Shot`、`DramaEpisodeFragment`、`DramaFragmentAssetRef`）；production 用真實的 `create_storyboard_shot` 等函式產生。另有欄位清單守門測試，ORM 欄位增減會使測試失敗。
- 沒有 ALTER、沒有連 DB、沒有改 contract。輸出是 plain dict（欄位命名依 KNIFE_01_PLAN 的 33 欄）。

## 名詞
- **雙向無損**：往返後完全相同（只有 production）。
- **LOSSY**：contract 沒有型別欄位可承接；值只放在 `extensions`，且無法從 contract 還原回來源表（唯讀 Adapter 才有）。**沒有任何欄位被默默丟棄**，每個 LOSSY 欄位的值都有測試確認保留在 `extensions`。
- **COERCED**：型別或語意被改寫，但資訊仍在 contract 欄位內。

## 1. production Shot（canvas JSON，`production_pipeline.py:449-541`）— 雙向
| 來源欄位 | contract 欄位 | 轉換 | LOSSY |
|---|---|---|---|
| shot_id / project_id / revision | 同名 | 直接；project_id、revision 須為 int（bool 拒絕） | 否 |
| target_duration_sec | duration | 直接 | 否 |
| approval_status | approval_state | 直接（draft/approved/retake_requested） | 否 |
| execution_mode | generation_profile.execution_mode | 包進物件 | 否 |
| camera（字串） | camera.legacy_label | 字串 → 物件 | 否（可還原） |
| title, prompt, order, duration(int), asset_ids, asset_revisions, stale, stale_reason, previs, video, video_history, video_task, video_task_history, previs_history, updated_at 及任何其他鍵 | `extensions.production`（原樣深拷貝）＋`extensions.source_keys` | 不映射 | 否（可還原；contract 暫無 title/prompt/order 欄，見需求） |
| contract 有、production 沒有的欄位（fps、lens、lighting、performance、emotion、pose/depth_refs、qa_requirements、locked_fields…、非預設的 director_mode/contract_version、camera 其他子鍵、generation_profile 其他子鍵） | 還原時寫入 shot 的 `director_core` 區段（純加法，JSON 無 schema） | 往返不遺失（有測試） | 否 |
- `director_mode`：production 沒有此語意。未指定時合成 `motion_comic` 並標 `extensions.director_mode_defaulted=true`（還原時不寫入，確保往返相同）。指定非預設值時會存入 `director_core.director_mode`。
- 結論：**LOSSY 清單為空**（`PRODUCTION_LOSSY == {}`，測試鎖定）。

## 2. 舊 `shots` 表（`models.py:155-181`）— 唯讀
| 來源欄位 | contract 欄位 | 轉換 | 分類 |
|---|---|---|---|
| id (int) | shot_id = `legacy:shots:<id>` | int → 字串；`parse_legacy_id` 可還原 | COERCED |
| project_id | project_id | 直接 | — |
| version | revision | Shot.version（管線版本）→ revision（語意近似，非同一計數器） | COERCED |
| duration (Float) | duration | float | — |
| camera (String64) | camera.legacy_label | 字串 → 物件 | COERCED |
| narration (TTS 旁白) | dialogue（原值另存 extensions.narration） | 語意近似 | COERCED |
| image_url | start_frame_ref | 直接；空值不輸出 | — |
| last_frame_url | end_frame_ref | 直接；空值不輸出 | — |
| audio_url | audio_refs[0] | 單值 → list | COERCED |
| shot_no | extensions.legacy_shot.shot_no | 無 order 欄 | **LOSSY** |
| overlay_title / overlay_subtitle | extensions.legacy_shot.* | 無對應 | **LOSSY** |
| img_prompt / video_prompt | extensions.legacy_shot.* | 無 prompt 欄（需 A 補） | **LOSSY** |
| segment_script | extensions.legacy_shot.segment_script | 無對應 | **LOSSY** |
| bgm_mood | extensions.legacy_shot.bgm_mood | 無對應 | **LOSSY** |
| image_ark_url | extensions.legacy_shot.image_ark_url | 與 image_url 同屬起始幀，只取 image_url | **LOSSY** |
| video_url | extensions.legacy_shot.video_url | 無輸出欄 | **LOSSY** |
| video_skip_reason | extensions.legacy_shot.video_skip_reason | 無對應 | **LOSSY** |
| status | extensions.legacy_shot.status | 管線狀態 ≠ approval_state，不映射 | **LOSSY** |
- director_mode 預設 `social_short`（短影音/科普管線，屬假設，可由參數覆寫）。
- LOSSY 共 11 項，測試鎖定集合與值保留。

## 3. `drama_episode_fragments`（`models_drama.py:161-183`）— 唯讀
| 來源欄位 | contract 欄位 | 轉換 | 分類 |
|---|---|---|---|
| id (int) | shot_id = `legacy:drama_episode_fragments:<id>` | 同上 | COERCED |
| episode_id | episode_id | 直接 | — |
| （fragment 無 project 欄） | project_id | **由呼叫端提供**（drama_episodes.project_id） | 輸入需求 |
| （無版本欄） | revision = 0 | 合成；`extensions.revision_synthesized=true` | 合成 |
| duration_sec (int\|None) | duration | → float；None 不輸出 | COERCED |
| asset_references[].asset_id | character_refs / prop_refs / scene_ref | → `legacy:drama_assets:<id>`；依呼叫端提供的 `asset_types` 分流；未知類型不猜，進 `extensions.unclassified_asset_ids`；多個 scene 只取第一個為 scene_ref，其餘進 `extensions.extra_scene_refs` | COERCED |
| sort_order | extensions.drama_fragment.sort_order | 無 order 欄 | **LOSSY** |
| content | extensions.drama_fragment.content | 無 description/prompt 欄（需 A 補） | **LOSSY** |
| cover | extensions.drama_fragment.cover | 是否等於 start_frame_ref 未確認，不映射 | **LOSSY** |
| video | extensions.drama_fragment.video | 無輸出欄 | **LOSSY** |
| params (JSON) | extensions.drama_fragment.params | 鍵集合未定義 | **LOSSY** |
| created_at / updated_at | extensions.drama_fragment.* | datetime → ISO 字串（`fromisoformat` 可還原含微秒與時區） | **LOSSY**（contract 無時間戳欄） |
- director_mode 預設 `motion_comic`（屬假設）。`asset_references` 若未 eager-load，須明確傳入 `asset_ids`。
- LOSSY 共 7 項。

## 4. 對 K01-A 的需求（我沒有改 contract）
實測（以 `git show 9a24c64:…/contract.py` 載入）：A 骨架的 `ShotContract` 對未知欄位採 pydantic 預設 `extra="ignore"`——adapter 輸出經它驗證後，`camera`、`duration`、`extensions` 都會被丟掉，只留 `shot_id/project_id/director_mode/revision/contract_version`。要讓本報告的「不丟棄」成立，A 需要：
1. `extensions: dict[str, Any]`（或 `extra="allow"`）。
2. 欄位：`duration`、`camera`（物件，含 `legacy_label`）、`dialogue`、`start_frame_ref`、`end_frame_ref`、`audio_refs`、`character_refs`、`prop_refs`、`scene_ref`、`episode_id`、`approval_state`、`generation_profile`，以及 plan 其餘 33 欄。
3. 建議新增 `title`/`prompt`（或 `description`）與 `order`，可讓目前 LOSSY 的 `img_prompt`、`video_prompt`、`content`、`shot_no`、`sort_order` 變成正式欄位。
4. `project_id` 為 int（與三套來源一致）；`shot_id` 為 str（production 為自訂字串、舊資料為 `legacy:*`）。

## 5. 對 K01-C 的對接
- `legacy_id`/`parse_legacy_id` 的格式與 C 的 `ids.py`（`legacy:<table>:<int>`）一致；整合時可改呼叫 C 的實作。本刀未 import C。

## 6. 未驗項
- 真實 PostgreSQL 資料（PARTIAL）；`asset_types` 的真實來源（DramaAsset.type）未接。
- 與 A 完整 contract（尚未交件）的驗證；目前只用 9a24c64 骨架驗證必填欄位。
- `director_core` 區段寫回 canvas document 後，既有 production 讀寫路徑（例如 `production_pipeline` 的重建、序列化）是否容忍多出的鍵，未測（本刀不改 production 程式）。
