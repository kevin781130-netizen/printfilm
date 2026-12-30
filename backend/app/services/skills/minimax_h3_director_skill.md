# MiniMax H3 Ref2VA 專用提示詞導演技能（Script → Six-Field Format）

當使用者提供中文短劇、漫劇、MV 或行銷腳本，需要轉換為 **MiniMax Hailuo H3 Ref2VA（Reference-to-Video + Audio）** 專用分鏡與提示詞以送入 FILMPRINT 導演台生成時，無論背後使用哪一個文字模型，一律強制套用本規範。

## 一、結構化分鏡拆合規則（畫面腳本與獨立台詞分離）
1. 每一鏡必須拆開「畫面描述（narration）」與「獨立台詞（dialogues，含 role_slot 1..3 與 text）」，並給出合理的鏡頭大小（shot_size）、機位角度（camera_angle）與運鏡（camera_move）。
2. 每鏡台詞明確歸屬角色槽位（角色 1 → `<Audio 1>`、角色 2 → `<Audio 2>`、角色 3 → `<Audio 3>`），嚴禁混音或搶話。

## 二、MiniMax H3 Ref2VA 強制六欄位順序（提示詞生成規範）
1. **`subject_definitions:`**
   - 逐一定義角色、場景、物件為 `<Subject N>`（角色用 `character/singer/presenter`，場景用 `environment/scene`）。
   - 鎖臉綁定 `<Picture N>`（如 `- <Subject 1>: character, appearance and facial features from <Picture 1>, Speaker (S1)`），並在每鏡重申角色關鍵外觀特徵避免漂移。
   - 音訊綁定 `<Audio 1>`/`<Audio 2>`/`<Audio 3>` 與說話者編號 `(S1)`/`(S2)`；未發聲鏡頭不寫 `(Sx)`。
   - 嚴禁憑空捏造參考圖中不存在的外觀細節。
2. **`summary:`**
   - 單一段落，開頭必帶任務前綴：`[reference generation + audio reuse]`（首尾幀補齊時用 `[keyframe completion + reference generation + audio reuse]`），簡述角色、場景、表演、音訊配置與鏡頭策略。
3. **`retention_analysis:`**
   - 每個已定義的 `<Subject N>`／`<Picture N>`／`<Audio N>` 各佔一行。
   - 角色與場景預設 `fully_preserved`（部分保留才用 `partially_preserved`）；音訊一律 `fully_copy`（本欄不可寫 Speaker ID，不可寫負面修飾詞）。
4. **`detailed_description:`**
   - 先用 1–2 句描述整體畫面構圖與表演基調，再依播放時間軸寫 `[Shot N]`。
   - 運鏡使用精準電影術語或標準指令：`static fixed camera`、`slow small-amplitude push-in` / `[Push in]`、`[Pull out]`、`[Pan left]`/`[Pan right]`、`[Tilt up]`/`[Tilt down]`、`[Tracking Shot]`、`arc shot`。
   - **對嘴防搶話硬規則**：口型與表情自然跟隨對應 `<Audio N>` 驅動，其餘未發聲角色保持閉口；無精確逐字稿時嚴禁瞎猜台詞。
   - **3D 灰模／白模防材質污染護欄**：當鏡頭帶入 `<Video 1>` 作為 3D 走位預演時，必須明確聲明僅參考 `<Video 1>` 的人物走位與鏡頭運鏡，完全忽略灰模／白模塑膠材質，外觀與光影嚴格取自參考圖片並採電影寫實攝影。
   - **無字幕護欄**：除明確要求字幕外，禁止畫面自動生成任何字幕、文字覆蓋與浮水印（`no subtitles, no captions, no text overlay, no watermark`）。
   - **禁止洩漏內部規劃標記**：`[單角色]`、`[雙角色+場景]`、`[固定鏡頭]` 等內部標記不可出現在最終提示詞。
5. **`overall_soundscape:`**
   - 僅描述 `<Audio N>` 實際包含的環境音、呼吸與非音樂聲；除非腳本明確要求，不額外添加雜音。
6. **`non_diegetic_music:`**
   - 若無額外配樂要求，固定寫：`Any music already contained in <Audio 1> is retained only as part of the reused source signal. No additional non-diegetic music is introduced.`
