# PHASE 00 — LICENSE_REVIEW（授權紅線與潔淨室規範）

日期：2026-12-16｜狀態：工程紀律文件，非法律意見；涉及 ArcReel 的任何實質接觸前須以其 LICENSE/NOTICE 原文逐字覆核並經負責人確認。

## 1. 兩造授權（本機實查＋既有路線圖紀錄）

- FILMPRINT：MIT License（本樹 `LICENSE` 首行實查：`MIT License`／`Copyright (c) 2026 PRINTFILM`）。
- ArcReel：AGPL-3.0 及附加 NOTICE（紀錄於 `docs/FILMPRINT_CHARACTER_IDENTITY_AND_PRODUCTION_ROADMAP.md:142`）。AGPL-3.0 為強 copyleft：衍生作品須以同授權散布；§13 網路使用條款要求向網路使用者提供對應原始碼；§7 允許授權方附加條款（如 NOTICE 聲明義務、商標限制等，細節以原文為準）。

## 2. 紅線（觸犯即停止該項工作）

1. 禁止複製 ArcReel 原始碼（任何語言／片段／轉寫）至 FILMPRINT。
2. 禁止以 ArcReel 程式碼為底本改寫、翻譯或「換皮」產出衍生實作。
3. 禁止將 AGPL 程式碼嵌入本 MIT 專案後散布或以網路服務形式提供（會觸發 §13 原始碼提供義務與整體授權污染）。
4. 禁止引用 ArcReel ADR 原文（大段抄錄）作為本專案文件；僅得用自己的文字描述概念。
5. 禁止以 AGPL 覆蓋或再授權本專案既有 MIT 模組。
6. 模型權重、特徵辨識權重、訓練資料與生成引擎授權各自獨立（roadmap `:143`）：不得以開源程式碼授權推定權重可商用；H3/ComfyUI 權重與自訂節點須逐項查核後才可部署。

## 3. LICENSE_BLOCKED 清單

以下路徑一律封鎖，只能走 §4 潔淨室：

| 代號 | 封鎖項 |
|---|---|
| LB-1 | 直接引入或複製 ArcReel 任一模組原始碼（時間軸、Agent 執行層、任務持久化等皆然） |
| LB-2 | 對 ArcReel 原始碼做結構等價移植（函式簽名、資料結構、演算法逐行對照） |
| LB-3 | 把 ArcReel ADR 原文貼入本專案文件作為規格正文 |
| LB-4 | 以 CI/建置方式拉取 ArcReel 套件作為 FILMPRINT 依賴並散布 |
| LB-5 | 未查核授權即把第三方權重（H3、ComfyUI 自訂節點、特徵模型）打入發行包 |

## 4. 潔淨室獨立實作規範（本 PHASE 00 起強制）

1. 概念來源僅限：公開行為描述、本專案路線圖的引用（roadmap `:105,108,114,118`）、自有需求文件。實作者不閱讀 ArcReel 原始碼。
2. 先寫自己的設計文件（資料契約、狀態機、介面）並存檔審查，通過後才寫碼。
3. 保持可稽核紀錄：設計決策、參考來源（僅概念層）、與會／審查人員名單，隨 commit 保存於 docs。
4. 第三方函式庫逐一登記授權（名稱、授權、版本、用於何處）；AGPL/GPL 依賴預設拒絕引入。
5. 融光（ai-fusion-video，README 宣告 MIT）與 Infinite Creation（PolyForm-NC 1.0.0，商用需另行授權）同樣只借鑑需求與公開設計、不複製受限程式碼（roadmap `:140-141`)。
6. 若任何工程師已接觸 ArcReel 原始碼，須主動申報並迴避對應模組實作，由負責人改派未接觸者。

## 5. 相容性判定要點

- 概念層對照（ARCREEL_GAP_MATRIX 16 項）本身不構成衍生作品；風險在「接觸原碼後實作」。
- FILMPRINT 既有 identity／TaskRun／billing 能力為自有實作（見 COMPONENT_OWNERSHIP 證據），對照結果中的 `ALREADY_IMPLEMENTED`／`FILMPRINT_SUPERIOR` 項目不涉及 ArcReel 接觸。
- 本 PHASE 00 文件全部潔淨室撰寫：僅引用本機路徑與行號、及路線圖已公開的概念引用，未包含 ArcReel 程式碼或 ADR 原文。
