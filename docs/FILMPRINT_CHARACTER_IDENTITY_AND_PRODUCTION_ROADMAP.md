# FILMPRINT — 角色定型與 Universal AI Film Studio 升級企劃

日期：2026-12-14（Asia/Taipei）｜狀態：PROPOSAL / NOT IMPLEMENTED
開發分支：`feat/filmprint-character-identity-20261214`
基準：`fix/printfilm-drama-episode-integrity-20261214` @ `ea7aa54e937fc8119ff98b16457837402268c257`。
GitHub compare 證實此基準比正式交付分支 `fix/knife02-model-evidence-20261212` @ `424af3656bd750c4b5930a9f9b711581639efee6` ahead 1 / behind 0。保留最新分集完整性修復與 SVG Code to Video 頁面。MAIN 禁止改動；禁止 force push。此文件不代表功能已實作或驗收。

## 0. 決策與目標

將 FILMPRINT 從本地／雲端通用生成與導演台，升級為能維持角色身份、分集連續性、可控自動製片及專業交付的工作台。先解決人物漂移，再完成自動化，最後才擴張後期與模型生態。不可另起第二套 Canvas、Asset DB、Agent Runtime、Scheduler、TaskRun、GPU Owner、Model Router 或計費系統。

三種模式共用一套領域狀態：人工導演（逐階段確認）、Agent 協作（提案與受控工具）、Autopilot（明確授權、可停止、可續跑）。預設維持現有人工操作。角色定型不依賴特定模型或 ComfyUI；不偷偷轉雲端，不硬寫 H3、Qwen 或特定權重名，不強制改用新的 UI 框架。

## 1. 現況與根因（固定 SHA 的程式碼證據）

- `backend/app/printfilm_studio/continuity_qc.py`：已有 NINE_SLOT_ROLES、configure_character_nine_slots、lock_character_revision、audit_project_continuity、evaluate_shot_qc、execute_targeted_retake。現行 QC 驗證引用、版本、過期及媒體可讀性，未見視覺身份比對；因此角色變臉仍可能 PASS。
- `backend/app/printfilm_studio/production_pipeline.py`：既有四階段 Asset → Storyboard → 3D Previs → Video；狀態在 Canvas production 文檔，已具 revision、stale、單鏡重生、遲到輸出拒收。
- `backend/app/models_drama.py`：既有 DramaAsset、DramaAssetEpisode、DramaFragmentAssetRef；不得假設 DramaAsset ID 和 Canvas production asset_id 天然等同。必須查清映射後再遷移，避免兩邊各有一個角色真相。
- `backend/app/printfilm_studio/integration/generation_inputs.py`：已有 story_asset_prompt、story_video_inputs、video_character_nodes、character_voice_references、prepare_inputs；是 Studio 生圖／影片參考資料實際組裝入口。
- `backend/app/printfilm_studio/agent/story_references.py`：分鏡引用限定當前劇本角色、場景節點，尚不能單靠此檢查保證所有出鏡角色之定型圖被 Provider 消費。
- `frontend/src/features/printfilm-studio/canvas/generationReferences.ts`：圖生影片限 1 張首幀；首尾幀限 2 張；全能參考有總數與各媒體上限。不得把三視圖誤當首尾幀。
- `backend/app/services/media_models/reference_limits.py`：模型能力與參考上限已有統一入口；真正支援身份控制與可傳圖數須依已驗證 Adapter 能力判斷。
- `frontend/src/features/printfilm-studio/production/ProductionPanel.tsx`：已有四階段、單鏡生成、取消、重試及回復；目前 UI 文字指出資產確認、分鏡、預演由 Agent/MCP 寫入。需要補上人可操作的角色定型入口及 QC 顯示，不另做第二套產線。
- `frontend/src/features/printfilm-studio/canvas/AssetLibraryPanel.tsx`：既有專案／我的素材、角色分類、匯入、生成、唯讀及編輯鎖。
- `frontend/src/pages/drama/AssetsStep.tsx`、`CharacterVoiceBindModal.tsx`、`EpisodeEditReferenceStrip.tsx`：漫劇既有資產、聲音與分鏡參考入口；需共用身份資料及解析服務。
- `backend/app/printfilm_studio/agent/runtime.py`：系統提示明確要求各階段停止等待使用者選下一步，不是完整無人值守。
- `frontend/src/pages/CodeVideoPage.tsx`：已有瀏覽器 SVG 動畫轉 WebM；不等同進階程式化電影引擎。
- `docs/FILMPRINT_FINAL_RELEASE_REPORT.md`：歷史回歸 4,278 pass、13 skip、0 fail；交付範圍為手動選模。模型同步／冷下載／來源核對／自動選模、無人值守交接、完整瀏覽器生成至匯出及 MCP 寫入仍有未驗項。不得以此舊數字宣稱新分支已通過。

## 2. P0 — Character Identity Engine（角色身份引擎）

### 2.1 角色定型規格

P0 修訂（使用者 2026-12-14 決策）：每個角色造型以一張三視圖合成圖（canonical character sheet）為身份母版，不要求 AI 輸出三個獨立檔案，不切割、不新增自動裁切流程。預設橫向三欄：正面、左側面、右側面，三者必須為同一角色、相同服裝、髮型、比例、畫風、中性表情、均勻光線及簡潔背景；全身完整、各欄互不重疊、避免文字、水印和裝飾。可依需要選擇傳統正／側／背模板，明確記錄 layout。單張圖即構成最低可用定型資料；現有九槽位保留相容，六／九視圖及獨立多圖僅列未來選配，不列 P0 必要功能。

流程：建立角色／匯入現有角色 → 一次生成或上傳一張三視圖母版（若已有正面參考，生成時可引用）→ 整圖預覽，確認三欄是同一人物 → 不合格則重生整張／人工修圖 → 鎖定 Look revision → 分鏡生圖時依 Provider 已驗證能力引用原圖。整張母版是身份參考而非分鏡首幀；提示詞明確要求生成單一場景、單一構圖，不照搬三欄、不複製同一角色成三人。Provider 不支援此參考或實測會複製拼圖時，標示不相容／待驗證，改由人工提供已定稿的單鏡圖或換用相容模型，不擅自切圖、不靜默丟棄身份參考。I2V 使用定稿分鏡圖，不能直接將母版作首幀。三視圖有助定型但不保證精準一致。

### 2.2 資料契約（提議，非現有 API）

身份：Character ID（角色穩定識別）、名稱與別名、身份描述、專案範圍、可選 Voice ID。
造型：Look ID（同一角色多套服裝／年齡／時期）、不可變 Look revision、style、canonical_sheet→已授權 asset ID + media version + SHA256 + layout（舊 slot 結構維持相容，不要求填滿）、角色／服裝結構描述、母圖來源與生成證據、狀態 DRAFT / REVIEW_REQUIRED / LOCKED / SUPERSEDED。
分鏡：shot_id / revision + character_id / look_id / look_revision + canonical sheet identity（及既有選配 slot identities）+ reference manifest hash + 模型與 adapter 版本、實際接受的 reference role、用量及 QC。
生成結果：artifact_id、task_id、輸入快照、原始檔案版本、選中版本、視覺 QC 報告；保留生成結果與選中決策分離，過期或晚到不得自動覆蓋新結果。

先以現有角色資產元資料、Canvas production revision 與既有媒體資產服務擴充；P0 不預先建立獨立角色資料庫。第一刀追查 DramaAsset ↔ Canvas production asset ↔ 分鏡引用 ID 的真實寫入和同步；如果需要規範化資料表，以正式遷移及單一寫入邊界為準，由 Chief 審查後才實施。兩種工作台必須讀同一身份資料；Canvas 只保留綁定與快照，不建立互相獨立的可編輯副本。舊專案無定型資料時仍可使用原流程（LEGACY / NOT_CONFIGURED），不得自動標為已驗收。已鎖定內容不得被 Agent 重新抽取／改 prompt 覆蓋；解鎖或換裝建立新 revision／Look，受影響下游標過期，不刪除歷史。手動選擇舊成果須保留決策紀錄。

### 2.3 前端接線（沿用 React/TS/Vite 現有導覽、對話框、API client）

| 現有位置 | 增量設計 |
|---|---|
| Studio `canvas/AssetLibraryPanel.tsx` | 角色卡顯示定型狀態、開啟「角色定型」；素材庫既有匯入、上傳、篩選照用 |
| Drama `pages/drama/AssetsStep.tsx`、`AssetLibraryPage.tsx` | 共用角色定型元件與身份 API；保留原角色／聲音卡 |
| Studio `PrintfilmStudioPage.tsx`、`WorkspacePanels.tsx` | 使用現有 dialog/panel shell，不新增獨立頂層工作台 |
| `canvas/StudioNodeCard.tsx`、`NodePanels.tsx`、`referenceAssetNode.ts` | 角色節點顯示 Look revision / 定型縮圖 / 未鎖定警示；不把每張 slot 強制變成新畫布節點 |
| `canvas/PromptComposer.tsx`、`VideoNodeSetup.tsx`、`generationReferences.ts`、`linkedNodeReferences.ts` | 展開實際有效參考，顯示角色、場景、風格、前鏡及首尾幀用途與模型容量；明示缺失或降級，不靜默丟圖 |
| `storyboard/StoryboardWorkspace.tsx`、Drama `EpisodeEditReferenceStrip.tsx` | 鏡頭角色／造型選擇、已鎖定參考清單、版本漂移、手動更新；共用 resolver |
| `production/ProductionPanel.tsx` | 既有 assets stage 內加入定型進度；鏡頭詳情增加視覺 QC／分幀檢視／原版本／定向重拍／人工接受 |
| `production/productionController.ts`、`productionModel.ts`、`productionApi.ts`、`productionClient.ts` | 擴充型別、服務端狀態、版本衝突與 action eligibility；不可另開輪詢器 |
| `features/printfilm-studio/api.ts`、`api/drama.ts` | 沿用現有認證、錯誤處理與 client；API 契約由後端定義 |

建議新增共用 `frontend/src/features/character-identity/`（實際落點以現有 import 邊界審查為準）：CharacterIdentityDialog、LookSelector、CharacterSheetPreview、ReferencePlanPreview、IdentityQcPanel、identityApi、types。不要複製兩套表單、不要使用 localStorage 當角色真相、不要把秘鑰或特徵向量暴露給一般前端。

UI 操作：素材庫→角色→「角色定型」→生成或上傳一張三視圖合成圖→整圖預覽／整圖重生→確認鎖定；P0 僅一張圖片欄位，不提供切割或三／六／九張上傳要求。分鏡卡顯示已綁角色與 Look；生成按鈕旁顯示「實際送出參考」與缺口原因；生成後 QC 卡列出身份、服裝、時間點和建議。所有主要狀態由後端回傳；支援載入、空態、錯誤、排隊、取消、唯讀、編輯鎖、重新載入及版本衝突；窄螢幕可捲動。現有簡體中文 UI 文案沿用專案 i18n 慣例，企劃使用繁體中文。

### 2.4 後端與生成接線

1. REST/Agent/MCP 共用 IdentityService 與既有專案授權；新增／擴充角色定型查詢、三視圖母版上傳/生成、確認、建立新 Look、分鏡參考預覽、視覺 QC。具體路由命名在第一刀核實 router prefix 後決定；不提供平行寫入捷徑。寫入採 expected revision/document version 與冪等 request ID。
2. `integration/assets.py`、`services/drama/asset_reference_views.py`：沿用既有媒體上傳、受權 URL、私有資產解析。禁止公開永久 URL、跨專案越權、任意檔案路徑與 SSRF。
3. `production_pipeline.py`、`agent/story_references.py`、`agent/story_workflow.py`：從已鎖定角色／造型解析分鏡引用，缺必需角色或版本不明時拒絕嚴格模式派發；舊模式相容但顯示未受控。
4. `integration/generation_inputs.py` 的 prepare_inputs 與 `integration/generation_routes.py`、`production_dispatch.py`、`production_lifecycle.py`、Drama/短片實際任務入口共用 reference resolver；逐一查清路徑，不只修 Studio。前端傳參不能作為唯一信任來源。
5. 依 `services/media_models/reference_limits.py`、strategy catalog、provider_adapters、ComfyUI registry 實際能力選參考：優先使用整張 canonical sheet 作一份身份參考，搭配必要場景、風格、前鏡；不得假設可提取單欄獨立圖。分鏡定稿圖優先固定身份；上一鏡只能輔助，不可替代角色母版或傳播錯誤。不能盲送九張；多人時保留身份與角色對應、順序／語義標籤，容量不足則要求換模型、先生成構圖圖或明確人工接受降級。
6. 模式嚴格區分 T2V、I2V、首尾幀、全能參考。I2V 若只收一張圖，先生成已通過身份 QC 的分鏡圖，再送首幀；首尾幀均需同角色一致；全能參考才依契約附額外身份圖。禁止把角色左右視圖當成影片的首尾幀或假稱 Provider 已消費所有參考。實際 manifest 記錄送出／拒絕／降級項及原因。
7. 能力允許時插入 IP-Adapter、InstantID、PuLID、LoRA 等可選身份控制 Adapter；無相容證據不啟用。不能宣稱 H3 支援所有控制技術。角色 LoRA 訓練另立選配項，需資料同意、授權及真實 smoke。
8. `continuity_qc.py`：保留 structural/media QC，新增獨立 visual_identity verdict（PASS / FAIL / REVIEW_REQUIRED / NOT_RUN / BLOCKED）；未取得可靠視覺證據不得 PASS。抽幀可從首／中／尾與轉場、動作、高風險片段取樣，依實測擴充；不聲稱稀疏抽樣等同全幀驗證。
9. 真人角色可用經授權、適配的臉部特徵模型（ArcFace 類），動漫／非真人使用經校準的角色特徵、局部外觀與 Vision LLM 輔助；服裝以遮罩/局部特徵、姿態與語義判斷。多人要先定位、追蹤及身份匹配，避免用整張圖相似度當人物身份。遮擋、背面、遠景、模糊／無臉等輸出「不可判定」或採合理替代證據。閾值由真人／動漫分開的正負樣本校準；不寫死 0.85 或宣稱 100% 準確。評分需保留模型/版本、採樣位置、信心、對照圖、分項理由。
10. 既有 GPU Lease 排程生圖→影片→視覺 QC，避免 RTX 5090 同時載入多個大型模型；輕量 QC 可依資源在 CPU 執行。未授權禁止雲端傳送人臉或作品。身份特徵僅專案用途、最小化保存、授權隔離與刪除；第三方程式、模型權重與訓練資料授權分別查核。

### 2.5 自動 QC、候選與重拍

生成後先存不可變結果，再做媒體與視覺 QC。FAIL 指出具體原因（身份、服裝、髮型、時序），只重做失敗的角色母版或鏡頭。沿用 execute_targeted_retake；初期預設人工觸發，後續 Autopilot 才在明確成本、次數、時間上限內重試（現有 MAX_TARGETED_RETAKES=5 是上限之一，不視為必定使用五次）。同鏡候選可並排對比並選優；保留所有有效候選與歷史，不能自動把人工選中的版本換掉。API timeout 不代表上游失敗，先取回原任務；不能因 QC 或下載問題無條件再購買一次生成。

## 3. P0 驗收門檻（先做此階段）

| Gate | 驗收 |
|---|---|
| ID-01 | 舊專案能開啟；一張三視圖母版即可定型，舊九槽位兼容；不切割、不強制多圖；缺圖、格式錯誤及不支援模型有明確提示 |
| ID-02 | 一次生成或上傳一張三視圖合成母版；同一角色可鎖定 Look；重開／重啟保留；其他角色、不同造型、跨集引用不混淆 |
| ID-03 | Canvas 與漫劇 UI 指向同一身份來源；編輯鎖、權限、並發 revision 衝突、舊資產映射及回滾驗證 |
| ID-04 | 模型能力矩陣：T2V/I2V/首尾幀/全能參考、多人、超額、缺失；前後端與實際 Provider payload 一致；無靜默降級 |
| ID-05 | 真人與動漫的正負樣本、換衣與不同人、背面與遮擋、角色互換；視覺 QC 區分 PASS/FAIL/REVIEW_REQUIRED/BLOCKED，保存證據 |
| ID-06 | 真實 5090 生成：至少兩個固定角色、每人一張三視圖母版（另檢查成片是否錯誤出現三欄或重複人物），涵蓋同角色不同鏡位、雙人同框、不同服裝、跨場／跨集；至少 6 個實際鏡頭（包括正、側、遠景、雙人與動作）。比較原流程及定型流程；同 prompt/模型/參數、可控時同 seed；人審盲評並記錄失敗，不以單一相似分數代替 |
| ID-07 | 單鏡重拍、候選不覆蓋、換版過期、晚到結果保留但不搶選、取消／重開與原任務取回；驗證 GPU lease 最終釋放 |
| ID-08 | Playwright 真實 UI：建立角色→生成／上傳一張三視圖母版→整圖預覽→鎖定→建立分鏡→預覽參考→派發→QC→定向重拍→重開；驗證最終媒體播放／下載 |
| ID-09 | 定向回歸後完整 backend / frontend / admin / build / migration / security；無新增未解釋失敗；輸出 commit SHA、實際環境、log、exit code、任務 ID、輸入輸出 hash、QC 證據 |

真實品質的驗收需實際作品測試；先建立 baseline 與測試集、凍結評估條件，再定可接受誤判率和品質門檻。資源不足、模型不相容、缺樣本只能標 BLOCKED/NOT_RUN。Mock PASS ≠ GPU PASS ≠ 視覺 PASS。不能因自動重試最後碰巧成功而隱去前面失敗。

## 4. 競品可參考能力與後續路線（不納入 P0 封版）

### P1 — 自動化製片與成本
- 參考 Infinite Creation：分階段 LLM→Image→TTS→Video；待辦以程式計算，不為查進度喚醒 35B 模型；預檢、恢復、模型卸載。沿用既有 scheduler、GPU lease、model selection policy、model pack discovery 與 readiness，不新增第二條全域隊列。
- 補齊 G09/G10/G11/G12 模型來源、Hash、下載／快取、自動選模及無人交接驗收；明確授權下載／選用，手動選模保留。LLM→Image→Video→Audio→Vision 可依 DAG 調度，資源互斥，確認卸載後才切換，超時保存 checkpoint。
- Autopilot 一次授權範圍（專案、模型、最大費用、重試數與時間、雲端是否可用）；每階段具 readiness、pause/resume、cancel、錯誤隔離，人工確認點由政策決定。禁止隱性成本或自動授權外部工具。
- 外部 Agent runtime（DeepSeek Harness、Claude Code、Codex、Qwen Code、Gemini CLI 或自定義受信任 runner）先用現有 `mcp_server.py` 18 工具及 MCP HTTP；補寫入、真實 GPU、進度、取消、專案隔離、session credentials scope 的驗證。可擴展標準工具，不複製任務平台、不以 CLI exit 0 當交付完成。MCP 預設唯讀。
- 參考 ArcReel ADR 0011/0012/0016/0017：提交、輪詢、下載、重拍各自分離；供應商 task ID 與提交上下文持久化；先取回原成果；API 無冪等時誠實揭露不確定。實際用量逐次呼叫記錄，訂閱內／未知費用不得當零，沿用 existing billing/usage。避免把估價當實付。

### P2 — 長篇作品與完整聲音
- 參考 ArcReel ADR 0006/0020、Infinite Creation canonical 參考及站位：人物聖經、劇情狀態、角色關係、時間線、場景座標／視線、服裝／年齡／音色／道具、分集前情；跨集以 Character ID 與 Look ID 延續，改稿需可追蹤。
- Project Memory 存專案內可閱讀的結構化內容、版本、來源、人工鎖；不同 Agent/LLM 可共享，與會話歷史、使用者通用偏好分離。不得預設安裝跨工程記憶插件；不把 A 專案人設帶入 B 專案。
- 單鏡多候選、視覺與語義評分、人工選優及有限自動重拍；P0 的身份 QC 是基礎。
- 沿用 voice/TTS、音訊任務與 FFmpeg；補背景音樂庫、配樂／環境音／音效、多角色音色一致、對白同步、音量標準化、多聲道混音；字幕 SRT 及有／無字幕成片。明確區分原生有聲模型、無聲影片＋後期音軌；模型不支援音訊時禁止錯誤派發。

### P3 — 專業後期與創作體驗
- 參考 ArcReel ADR 0007/0008：獨立非破壞性多軌時間軸，具名剪輯版本與 revision conflict；片段 identity、入／出點、節奏、轉場、字幕、音樂與音量；分鏡重排不覆蓋已剪節奏。素材更換不足時保留原時長並提示缺口；匯出固定素材版本。
- 沿用現有 CompositionEditor、dramaEpisodeVideoTimeline、媒體合成，先查缺口再擴充；不另造平行剪輯資料。
- 剪映（中國大陸版）草稿輸出先做相容測試；CapCut、DaVinci Resolve（例如經驗證的交換格式）屬獨立後續項，不能宣稱 ArcReel 已支援。保留 MP4/WebM、SRT 與專案版本。
- 參考融光：在既有 Canvas/Agent 面板增加引用與工具執行透明度、流程模板、版本比較、協作權限與編輯衝突，沿用 RecipeLibrary、CollaborationOverlay 等，不重做無限畫布。
- 參考 ArcReel ADR 0023：專案封裝包含實際素材、劇本、剪輯、身份版本及可選歷史；不帶密鑰、登入、暫時 URL、實例任務、計費資料。匯入驗證 schema、hash、路徑與大小，目標實例重新映射資產及資格；跨機復原驗收。

### P4 — 差異化與引擎生態
- Code to Video：沿用 CodeVideoPage 現有 SVG 初階；以受控模板＋隔離渲染研究 HyperFrames、Remotion、Motion Canvas、Manim 等方案；先審授權、資源與安全，再選最小引擎。確定性逐幀、可編輯文本、音訊字幕、影片輸出；禁止任意未受信任程式碼在主應用執行。
- 3D 導演台：現有 scene3d.ts 有簡單人物／方塊、攝影機、關鍵幀與軟體投影。逐步加入角色骨架、動作、燈光、鏡位與攝影機路徑，可選 Blender/其他引擎 Adapter；深度、姿態與預演圖成為真正影片控制輸入（須相容能力）。
- ComfyUI JSON：沿用 workflow_registry / workflow_store / trust / contract / readiness。補導入、節點映射、能力檢查、試跑與發布，工作流可轉受控 Skill 定義但不自動信任任意節點程式碼。維持原生推論／雲端 API 並列。
- Model Pack 生態：能力標準、權重組件、來源、SHA、授權、版本、Adapter compatibility、smoke 證據；不以發現權重或模型名稱代替 READY。

## 5. 實施順序與停線規則

KNIFE 01（先執行）：只讀接線盤點＋定向測試 baseline；畫出 Studio、Drama、短片從 Asset → UI → API → reference resolver → Provider → TaskRun → QC 的真實函式與欄位；釐清同一角色的跨表／畫布映射、引用上限及實際 payload；輸出差距清單、最小變更檔案、資料遷移決策、測試樣本計畫。若缺少本機實測環境，先保留 BLOCKED。不得修改正式功能。
KNIFE 02：角色身份／Look revision 契約與資料遷移、舊專案相容、權限與單一寫入邊界。
KNIFE 03：共用單張三視圖母版 UI、生成／上傳、整圖預覽、整圖重生、鎖定與版本；不做切割與多槽位新 UI。
KNIFE 04：分鏡綁定、三種入口共用參考解析、Provider 能力和實際 payload 證據。
KNIFE 05：視覺 QC、候選、定向重拍、避免誤 PASS；先測樣本再校準。
KNIFE 06：5090 真實多鏡、雙角色、跨集、瀏覽器、取消恢復、全回歸及封版。P0 未通過不得宣告身份一致性完成。P1–P4 各自另立分支/里程碑；不在本分支偷加全自動、剪輯器或新渲染框架。

開發每刀只改必要檔，先保護既有使用流程；不為「完整」而新增功能。工作紀錄區分已實作、Mock、真實運行、未測、外部阻塞；新測試不能修改既有期望以掩蓋缺陷。Chief 作架構裁決；工程師做增量；本地 Qwen 可唯讀獨立審查、定向及全量回歸；付費模型留給難題。不允許同時多個大型 GPU 任務。每刀提交正常 commit、報告證據與風險；經使用者核准才進下一刀。最後正常 push 本分支並回讀 SHA；不合併 MAIN、不 force push。

## 6. 來源與授權

本專案固定基準：[原始碼](https://github.com/kevin781130-netizen/printfilm/tree/ea7aa54e937fc8119ff98b16457837402268c257)；[既有交付報告](https://github.com/kevin781130-netizen/printfilm/blob/ea7aa54e937fc8119ff98b16457837402268c257/docs/FILMPRINT_FINAL_RELEASE_REPORT.md)；[MCP 接入](https://github.com/kevin781130-netizen/printfilm/blob/ea7aa54e937fc8119ff98b16457837402268c257/docs/PRINTFILM_MCP_CONNECTION_GUIDE.md)。
- [融光 ai-fusion-video](https://github.com/Stonewuu/ai-fusion-video)：README 宣告 MIT；參考 Agent、協作畫布、模板、ComfyUI 工作流映射；依法保留授權與聲明。
- [Infinite Creation](https://github.com/SwotAtmk/infinite-creation)、[Agent 架構](https://github.com/SwotAtmk/infinite-creation/blob/main/docs/agent-architecture.md)：PolyForm-NC 1.0.0，商用需另行授權；僅借鑑需求與公開設計，獨立實作，不複製受限程式碼；個別 vendor/skills 另核授權。
- [ArcReel](https://github.com/ArcReel/ArcReel)、[ADR](https://github.com/ArcReel/ArcReel/tree/main/docs/adr)：AGPL-3.0 及 NOTICE，涉及衍生作品與網路服務原始碼義務；預設不直接引入程式碼，先評估授權；重點 ADR 0006/0007/0008/0011/0012/0016/0017/0020/0023。其 README 僅確認中國大陸版剪映，CapCut 未驗證。
- 模型、特徵辨識權重、素材和生成引擎另有授權；禁止以開源程式碼授權推定權重可商用。

查核界限：已讀遠端目錄、上述關鍵程式及競品文件，沒有接觸使用者 Windows 未推送工作樹、沒有執行實機或驗證競品成片、沒有直接修改功能程式碼；所有新契約、路由、模組名與順序為企劃提案。若本機 HEAD 比遠端新，進入實作前先核對，避免遺失修復。
