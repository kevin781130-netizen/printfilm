# PHASE 00 — DEPENDENCY_GRAPH（KNIFE 05–15 依賴與關鍵路徑）

日期：2026-12-16｜序號來源：KNIFE 05/06 為既有路線圖明定（`docs/FILMPRINT_CHARACTER_IDENTITY_AND_PRODUCTION_ROADMAP.md:132-133`）；KNIFE 07–15 為本審計依路線圖 P1–P4（`:100-124`）與缺口盤點推導之建議序號，非既有官方編號，執行前須經負責人核准。

## 1. 刀次定義與前置

| 刀 | 主題 | 前置 | 交付要點 |
|---|---|---|---|
| KNIFE 05 | 視覺 QC＋候選＋定向重拍防誤 PASS | KNIFE 04 ✅ | 獨立 visual verdict（模型/版本/信心/分項理由）；樣本校準（真人/動漫分開閾值，禁寫死 0.85）；雙鎖定收斂（COMPONENT_OWNERSHIP §2.1);NOT_RUN 不得 PASS |
| KNIFE 06 | 5090 真實多鏡封版（P0 關門） | KNIFE 05 | ≥2 角色×三視圖母版、≥6 鏡（正/側/遠景/雙人/動作/換裝/跨集）、盲評記錄；H3/ComfyUI 實機權重與 workflow 就緒（見 RISK R-02) |
| KNIFE 07 | MCP Agent 入口收斂（`/api/agent/mcp`＋scoped identity＋錯誤 200 化） | —（可與 05 並行） | 廢除 query `allow_write` 與 Admin JWT 直寫；三級 scope；per-token 限流；吸收平行分支 Phase 1 成果（424af36 祖先，rebase 成本低） |
| KNIFE 08 | Unified Tool Registry＋13 Resources 真實端點 | KNIFE 07 | 11 支以現有資料直出＋freshness 欄位；`qc/policy`、`errors/catalog` 先收斂常數 |
| KNIFE 09 | Autopilot 有界編排（授權範圍/預算/次數/時間 pause-resume) | KNIFE 05＋06＋07 | 無 QC 不自動放行；retry 計費上限硬限；沿用 `classify_failure` auto_retry=False 哲學 |
| KNIFE 10 | DAG 串行調度強化（LLM→Image→Video→Audio→Vision 卸載確認/checkpoint) | KNIFE 06 | 5090 單模型常駐；卸載覆核後切換；超時先取回原成果 |
| KNIFE 11 | 專案封裝匯出/匯入（概念對照 #15/#16，潔淨室） | KNIFE 10（可部分並行） | 去密鑰/暫時 URL；匯入驗證 schema/hash/路徑/大小＋資產重映射；跨機復原驗收 |
| KNIFE 12 | 非破壞多軌時間軸（概念對照 #11/#12/#13，潔淨室） | KNIFE 11（匯出釘選介面） | 具名剪輯版本＋revision conflict；片段 identity/入出點/轉場/字幕/音樂 |
| KNIFE 13 | Project Memory（人物聖經/劇情狀態/跨集前情，精選縮減版） | KNIFE 02 ✅（可提前並行） | 只做聖經＋前情＋關係鎖（座標/視線維度延後，見 §3) |
| KNIFE 14 | Studio assembly/export 收斂（三域合成統一＋匯出釘選） | KNIFE 06 | 補 studio 缺位入口；與 KNIFE 12 共用釘選契約（可合併評估 §3) |
| KNIFE 15 | Code-to-Video／3D 導演台深化（P4 選配） | KNIFE 06（可選） | 受控模板研究先行；授權與資源審查前置 |

## 2. 依賴圖（文字版）

```
KNIFE04(已完成) ──► KNIFE05 ──► KNIFE06 ──┬─► KNIFE09(Autopilot MVP 收官)
                    │            ├─► KNIFE10 ──► KNIFE11 ──► KNIFE12
                    │            └─► KNIFE14 ◄──(共用釘選契約)── KNIFE12
KNIFE02(已完成) ──► KNIFE13（可並行）
（獨立）KNIFE07 ──► KNIFE08 ──► KNIFE09
KNIFE06 ──► KNIFE15（選配，可無限延後）
```

## 3. 最短關鍵路徑 — Autopilot MVP（4 刀）

定義 MVP：Agent/Director 可在明確授權與預算內，自主完成「定型→分鏡→生成→視覺 QC→有限重拍」閉環並由人工抽檢，且全程可停止可續跑。

1. **KNIFE 05**（視覺 QC 地基）：沒有視覺判決，Autopilot 只能盲跑——此刀不可跳過、不可縮減為契約 QC。
2. **KNIFE 06**（5090 真實驗證）：Mock PASS ≠ GPU PASS；無實機證據不得開 Autopilot 付費閘門。
3. **KNIFE 07**（Agent 入口收斂）：外部 Agent（DSH）接入的身份與權限地基；與 05 可並行，工期不佔關鍵路徑串行時間。
4. **KNIFE 09**（有界編排收官）：依賴 05+06+07 齊備後一次到位（授權範圍、費用/次數/時間硬限、pause/resume/cancel、錯誤隔離）。

關鍵路徑長度 = 05 → 06 → 09（07 並行）。總工期取決於 KNIFE 06 實機權重就緒（RISK R-02，為最可能瓶頸）。

## 4. 合併／縮減／延後（明確清單）

| 處置 | 對象 | 理由 |
|---|---|---|
| 合併評估 | KNIFE 14 併入 KNIFE 12 尾段 | assembly 是時間軸匯出的執行端；共用釘選契約，分開做兩次易分叉。先做 14 的最小 studio 入口，12 再擴多軌 |
| 縮減 | KNIFE 13 只做「人物聖經＋跨集前情＋角色關係鎖」 | 場景坐標/視線（#8) 缺 previs 3D 結構支撐，延後至 KNIFE 15 深化時一併處理 |
| 縮減 | KNIFE 08 的 `qc/policy`、`errors/catalog` 先收斂常數再出端點 | 常數散落多檔（continuity_qc/lifecycle/dispatch），硬出端點會回錯誤資料 |
| 延後 | KNIFE 15（Code-to-Video/3D 深化） | P4 選配，不阻塞 MVP；先審授權與資源 |
| 延後 | 剪映/CapCut/DaVinci 交換格式 | 路徑圖 `:116` 已明示屬獨立後續項，不得提前宣稱相容 |
| 不做 | 另起第二套 Agent Runtime／Scheduler／Canvas | 路線圖鐵律（`:10`），Autopilot 一律建在既有 runtime 上 |

## 5. 停線規則（沿用路線圖 :135）

每刀只改必要檔案；工作紀錄區分已實作／Mock／真實運行／未測／外部阻塞；經核准才進下一刀；正常 commit、禁止 force push、禁止合併 MAIN。
