# PHASE 00 — ARCREEL_GAP_MATRIX（16 項概念對照）

日期：2026-12-16｜方法：潔淨室對照。本矩陣僅對照「概念能力」層級——來源為本專案路線圖對 ArcReel 公開 ADR 概念的引用（`docs/FILMPRINT_CHARACTER_IDENTITY_AND_PRODUCTION_ROADMAP.md:105,108,114,118,142`），未接觸 ArcReel 原始碼。判定值：`ALREADY_IMPLEMENTED`／`FILMPRINT_SUPERIOR`／`EXTEND_EXISTING`／`NEW_REQUIRED`／`LICENSE_BLOCKED`（表示該路徑只能潔淨室獨立實作，禁止引用原碼，見 LICENSE_REVIEW）。

| # | 概念項（對照來源） | FILMPRINT 真實狀態（證據） | 判定 |
|---|---|---|---|
| 1 | 提交／輪詢／下載／重拍分離（ADR 0011/0012 概念） | TaskRun 狀態機＋Scheduler 分離提交與輪詢；重拍走 lifecycle 正式路徑（`production_lifecycle.py:257` 拒非現行任務重試）；下載僅逐鏡記錄，無獨立下載階層 | EXTEND_EXISTING |
| 2 | 供應商 task ID 持久化（ADR 0012） | TaskRun 綁定 provider task 身份，STALE_VIDEO_TASK 全面拒收錯位任務（`production_pipeline.py:783,786,792`） | ALREADY_IMPLEMENTED |
| 3 | 提交上下文持久化＋先取回原成果（ADR 0016/0017） | previs_sha256/storyboard_revision 提交上下文入 payload（`production_dispatch.py:194,227`）；retry 要求上游確認終止才可重派（`production_lifecycle.py:165`） | EXTEND_EXISTING |
| 4 | API 無冪等時誠實揭露不確定（ADR 0017） | 客戶端 `client_request_id`＋409 防重（`mcp_server.py:320`）；但上游無冪等情境尚無「不確定」專用狀態揭露 | EXTEND_EXISTING |
| 5 | 逐次用量記錄、估價≠實付（ADR 0016） | `services/billing/` 逐次記帳與估價分離，費用歸專案擁有者（`production_dispatch.py:254`） | FILMPRINT_SUPERIOR |
| 6 | 人物聖經／劇情狀態／角色關係 Project Memory（ADR 0006/0020） | 僅角色身份資料（`character_identity.py`）與 agent story 節點；無專案級劇情狀態／關係結構化記憶，Agent context 為截斷式（`runtime.py:42-49` 最近 8 條×500 字） | NEW_REQUIRED |
| 7 | 劇情時間線與跨集前情（ADR 0006） | 有分集/分鏡結構（drama 域）與 agent story_workflow，但跨集前情模型未建 | EXTEND_EXISTING |
| 8 | 場景座標／視線／站位持續狀態（ADR 0020） | 僅 3D previs 渲染（`production_pipeline.py:555` 檔名含 revision），無持久化站位/視線狀態 | NEW_REQUIRED |
| 9 | 服裝／年齡／音色／道具連續性（ADR 0020） | Look 含 style/appearance/costume（`character_identity.py:40-42`）；音色引用既有（voice bind）；年齡/道具無獨立維度 | EXTEND_EXISTING |
| 10 | Character ID＋Look ID 跨集延續、改稿可追蹤（ADR 0006） | character_id（uuid hex）＋look_id＋look_revision＋三域綁定＋歷史保留（`character_identity.py:330,359,383-385`；`reference_resolver.py:66-99` 三域解析） | FILMPRINT_SUPERIOR |
| 11 | 非破壞多軌時間軸剪輯（ADR 0007） | 無多軌編輯器；僅分集預覽分段計算（`frontend/src/lib/dramaEpisodeVideoTimeline.ts:34-63`） | NEW_REQUIRED |
| 12 | 具名剪輯版本＋revision conflict（ADR 0007/0008） | Canvas document_version CAS 存在（`character_identity.py:271`），但無具名剪輯版本概念 | NEW_REQUIRED |
| 13 | 片段 identity／入出點／節奏／轉場／字幕／音樂音量（ADR 0008） | shot/fragment identity 與 duration/order 已有；轉場（僅硬切）、LUFS、.ass 軟字幕為已知缺口（W193 盤點） | EXTEND_EXISTING |
| 14 | 匯出固定素材版本（ADR 0008） | compose 以現行版本組裝（`ffmpeg_compose.py:1098`、`episode_compose.py:102`），無「匯出釘選版本」正式契約 | EXTEND_EXISTING |
| 15 | 專案封裝可攜（素材＋劇本＋剪輯＋身份版本，去密鑰/暫時 URL）（ADR 0023） | `backend/app/api` 內專案匯出/匯入 API 零命中 | NEW_REQUIRED |
| 16 | 匯入驗證 schema/hash/路徑/大小＋資產重映射（ADR 0023） | 無匯入路徑可驗證（依賴 #15） | NEW_REQUIRED |

## 授權路徑總則

- 以上 16 項的**概念**皆可潔淨室獨立實作（`CLEAN_ROOM_OK`）；任何以 ArcReel 程式碼或 ADR 原文為底本的實作一律 `LICENSE_BLOCKED`（AGPL-3.0，見 LICENSE_REVIEW 紅線）。
- 優先序建議：#6/#7（Project Memory）與 #15/#16（封裝匯入）為 KNIFE 後續項；#11/#12（時間軸）列 P3；#1/#3/#4 為既有管線的強化項，並入 KNIFE 05–06 驗證範圍。
