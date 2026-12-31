# 嚴格時間碼提示詞技能（Strict Timecode for H3 Prompts）

整合環節：**H3 提示詞組裝**（`skill_prompt` 的 `detailed_description` 段）為主；長文本時加用**自動拆鏡前的時間碼映射表**。
使用方式：在導演台上傳並選取本檔。導演台同一時間只啟用一份 SKILL，啟用後取代內建 H3 預設，所以本檔內含六欄位順序摘要與 H3 基礎護欄（第五、六節）。

## 一、時間碼格式（每鏡的 `skill_prompt` 內）
`detailed_description:` 欄位寫法：
```
整體構圖與表演基調（1–2 句）
[Shot 1 | 00:00–00:04] 景別＋機位＋唯一主導運鏡。起點：…。動作鏈：（誰觸發→如何發生→身體或物件如何回應）。終點：…
[Shot 2 | 00:04–00:09] …
```
硬規則：
1. 第一段從 `00:00` 開始。
2. 相鄰兩段首尾相接：後一段的起點 = 前一段的終點；不重疊、不留空。
3. 最後一段的終點 = 本鏡 `duration_s`（單位秒，格式 `mm:ss`）。
4. 每段至少 1.5 秒；一鏡最多 5 段；每段只有一種主導運鏡（固定鏡頭不得同時寫推進或環繞）。
5. 台詞寫在所屬時間段內，標明說話人與 `<Audio N>`；該段長度必須容納台詞（中文字數 ÷ 4 秒＋0.5 秒反應）。
6. 只寫時間段內看得見、聽得見的內容；不得把下一段才發生的事提前寫入。
7. 時間碼只出現在 `detailed_description` 內，且不得再寫其他格式的時間標記。

## 二、長文本映射表（劇本超過約 550 字時，先在心中完成再逐鏡寫）
| 鏡 | 對應原文（首句…末句） | 原文字數 | 台詞字數→秒 | 時間碼區間 | 事件（一句話） |
先用映射表把全文切成不重疊、不遺漏的連續區段，確認每段原文都有鏡頭承載，且各鏡 `duration_s` 加總符合總時長，再開始寫每鏡的提示詞。不要輸出映射表本身，只輸出 JSON。

## 三、與其他欄位的關係
1. `duration_s` 為整數，短劇 5–15、MV 5–8，必須等於最後一段的終點。
2. `dialogues` 的台詞必須逐字出現在對應時間段內；時間段放不下台詞時，先減動作，不刪台詞。
3. `shot_size`、`camera_angle`、`camera_move` 填第一段的設定；之後段落若有變化，寫在該段的描述內。

## 四、驗證器設計（目前只作自檢；請在輸出前逐項確認）
- V1 每個 `skill_prompt` 至少含一段 `[Shot N | mm:ss–mm:ss]`。
- V2 第一段起點為 `00:00`。
- V3 相鄰段首尾相接，沒有重疊或空隙。
- V4 最後一段終點等於 `duration_s`。
- V5 每段 ≥ 1.5 秒，段數 ≤ 5。
- V6 每段只有一種主導運鏡。
- V7 每段內的台詞字數所需秒數 ≤ 該段長度 − 0.5。
- V8 `[Shot N]` 的 N 從 1 連續遞增。

## 五、六欄位順序摘要（`skill_prompt` 結構）
`subject_definitions:` → `summary:`（開頭 `[reference generation + audio reuse]`）→ `retention_analysis:` → `detailed_description:`（本檔規則作用於此）→ `overall_soundscape:` → `non_diegetic_music:`。
鎖臉綁定 `<Picture N>`，聲音綁定 `<Audio N>` 與說話者 `(S1)`／`(S2)`；未發聲鏡頭不寫 `(Sx)`。

## 六、共通相容契約與 H3 基礎護欄（本檔獨立使用時不可省略）
1. 只輸出 JSON 物件 `{"shots":[...]}`，不要 markdown 圍欄或說明文字。
2. 每鏡鍵：`shot_no`、`duration_s`、`narration`、`shot_size`、`camera_angle`、`camera_move`、`dialogues`（至多 3 條，`role_slot` 1–3、`text`、`emotion` 取自 平靜／開心／生氣／悲傷／緊張低語／驚訝）、`scene_slot`（1–3 或 null）、`skill_prompt`。
3. 角色 1／2／3 的台詞只能對應 `<Audio 1>`／`<Audio 2>`／`<Audio 3>`，其他角色閉口，嚴禁搶話與瞎猜逐字稿；外觀鎖定 `<Picture N>`，不憑空新增外觀。
4. 帶入 `<Video 1>` 作為白模預演時，聲明只參考人物走位與鏡頭運鏡，完全忽略灰模塑膠材質。
5. 除非腳本明確要求，一律加上：`no subtitles, no captions, no text overlay, no watermark`。
6. 不得把內部標記（如驗證編號 V1–V8、映射表）寫進 `skill_prompt`。
