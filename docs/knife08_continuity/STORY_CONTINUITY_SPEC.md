# STORY_CONTINUITY_SPEC｜KNIFE 08 Story 跨集連續性引擎

- 切片：FILMPRINT-K08-B-SCENE-STORY-RULES（W1093）。
- **base 重錨**：`617729c8e9795558485d9a4feafa800e17192e4c`。
- **舊規劃錨點已過期（如實）**：`e00ff9e2a08f1874a2617f3a2cf6c8f6073eafa6` 與 `47f051a3` 不再作為本切片基準。
- **不重做 K05 攝影規則（如實）**：180°軸線／正反打／視線檢查等属 `director_core/cinematography_rules.py`（K05）——本切片零重触；K05 警告之消费经 `ContinuityEngine.ingest_external_warnings`（K08-C 整合入口），不重做、不修改。
- **分層測試**：L1–L4＝純 CPU（已實跑全綠：20 passed）；**L5 真 GPU 視覺比對一律 `GATED NOT RUN`**。
- 零新增第三方依賴（純 stdlib）。實作：`backend/app/services/continuity_engine/story_state.py`（命名空間包——無 `__init__.py`；contract 由並行 K08-A 負責，本切片嚴禁建立）。

## 1. 定位

以 `episode_id` 為鍵的 Story 跨集連續性引擎——**對接 K02 集數層級**（`models_drama.DramaEpisode`／`schemas_drama` 語彙；本切片不修改任何既有模型）。`StoryContinuityEngine(episodes, story)`：episodes 插入順序＝集數順序；story 為跨集層級狀態。

## 2. 七類檢查（rule_id 皆 `story_*`；confidence=1.0＝事實確定性，非模型分數）

| # | rule_id | severity | 檢查 | 必報条件 |
|---|---|---|---|---|
| 1 | `story_character_knowledge_early` | P0 | character_knowledge | `learned_episode < revealed_episode`（提前知道尚未發生的秘密）；秘密未定義揭示集→不報（資料不足非矛盾） |
| 2 | `story_relationship_contradiction` | P1 | relationships | 同一角色對同一集有多個不同 status |
| 3 | `story_timeline_order` | P1 | timeline_order | **声明顺序**逐对：同集 order 递减、或后集 order 小于前集（倒序矛盾；排序会掩盖声明倒序故不排序检查） |
| 4 | `story_prev_episode_state_mismatch` | P1 | prev_episode_state | 前集 `ending` 與次集 `opening` 共鑰欄位值不符 |
| 5 | `story_foreshadowing_unplanted`／`story_foreshadowing_repeat` | P1 | foreshadowing | 未埋设直接標回收（planted=None 而 paid）／重複回收（paid 多次） |
| 6 | `story_costume_undeclared_change` | P2 | costume_history | 相連記錄造型不同而後者未 `declared_change` |
| 7 | `story_prop_ownership_conflict` | P0 | prop_ownership | 同一唯一道具重疊區間（from<=他 to 且 他 from<=to）歸屬兩角色；顺序交接不重叠→合格 |

Warning dict：`rule_id`／`layer="story"`／`severity`／`confidence`／`evidence`（含关联角色/集/事件/道具与前后值）／`episode_id`（主关联集）／`related_episodes`（排序 list）／`shot_ids=()`。

**如實揭露**：story warning 以集為鍵、`shot_ids` 為空——轉接 K08-A `ContinuityWarning`（要求 shot_ids 非空）属 integration wiring 切片的適配層職責；本切片不建 contract 依赖、不越界改 K08-A 契約。

## 3. 輸入契約與 fail-closed

- `add_episode`：ep_id 非空、state 為 mapping、重複集→ValueError（`DUPLICATE_EPISODE`）。
- timeline 事件 `episode_id` 未定義→ValueError（不靜默跳過）。
- 結構非法型別→ValueError（fail-closed）。

## 4. 未驗證（如實）

1. L5 真視覺比對：`GATED NOT RUN`。
2. 與 K02 實際集數資料的 production wiring（從 DB 讀 episodes 餵入引擎）属后续切片。
3. 伏筆「未回收」（埋設而未回收）本切片不報（僅報工單指定之未埋設回收／重複回收）——如實；如需 P3 提示属后续。
4. 变异测试未跑；K01–K07 檔零触碰；未 push；零新第三方依赖。