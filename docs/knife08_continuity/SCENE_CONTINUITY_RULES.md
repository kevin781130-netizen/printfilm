# SCENE_CONTINUITY_RULES｜KNIFE 08 Scene 連戲規則

- 切片：FILMPRINT-K08-B-SCENE-STORY-RULES（W1093）。
- **base 重錨**：`617729c8e9795558485d9a4feafa800e17192e4c`（KNIFE 07 結案 HEAD）。
- **舊規劃錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 與 `47f051a3` 不再作為本切片基準。
- **分層測試**：L1–L4＝純 CPU（已實跑全綠：20 passed）；**L5 真 GPU 視覺比對一律 `GATED NOT RUN`**。
- 零新增第三方依賴（純 stdlib）。實作：`backend/app/services/continuity_engine/scene_rules.py`（命名空間包——**無 `__init__.py`**，由並行 K08-A 負責契約檔，本切片嚴禁建立）。

## 1. 範圍與非範圍

- **範圍**：同場景連續鏡頭間「未聲明突變」檢查——六欄位：`location`／`time_of_day`／`weather`／`lighting`／`props_present`／`spatial_relation`。
- **非範圍（不重做 K05）**：180°軸線／正反打／視線／景深等攝影規則属 `director_core/cinematography_rules.py`（K05）——本模組**僅消費其「鏡頭對」概念**，檢查範疇為場景狀態連續性，零重疊、零修改。

## 2. 規則契約

- 輸入：`scene = {scene_id, episode_id?, shots: [{shot_id, time_skip?, scene_transition?, state?}]}`（list 順序＝敘事順序）。
- **合法跳轉**：後鏡 `time_skip=True` 或 `scene_transition=True` → 該對跳過（不誤報）。
- 未聲明突變→warning dict：`rule_id="scene_<field>_mutation"`、`layer="scene"`、`severity`（location/time_of_day＝P0；weather/props_present/spatial_relation＝P1；lighting＝P2）、`confidence=1.0`（**事實確定性——突變確實發生；非模型分數，≠生成品質**）、`evidence`（欄位／前後鏡 shot_id／前後值／change——props_present 為 added/removed 差集，list/set 正規化 frozenset 順序不影響）、`shot_ids`（前後鏡二元組）、`scene_id`、`episode_id`。
- 後鏡**未聲明欄位**（前鏡有值、後鏡缺）＝突變（fail-closed；`current_value=None` 入 evidence）。
- fail-closed 輸入守衛：`scene_id`／`shot_id` 空、`shots` 非 list → ValueError（不靜默放行）。

## 3. 未驗證（如實）

1. L5 真視覺比對（像素級場景一致性）：`GATED NOT RUN`。
2. 與 K08-A `ContinuityWarning` 的物件化接線属 integration wiring 切片（本切片產 raw dict；contract 檔由 K08-A 負責）。
3. production wiring（實際場景資料來源、UI）未實作；变异测试未跑。