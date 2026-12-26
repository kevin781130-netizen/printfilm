# TIMELINE_AUDIO_SPEC｜KNIFE 06 時間軸/音訊規格（K06-C 切片落檔）

- 日期：2026-12-21｜切片：FILMPRINT-K06-C-EDL-EXCHANGE-R3（#W1013，止損改派自逾時 #W1009）
- **重錨（K06_PLAN_QA 校正 1）**：本切片基準＝`47c1d769aad22e2da5157889da12266de390ce0c`
  （branch k06/c-edl-exchange @ wt-k06-c）。K06_PLAN_QA（#W969）原校正錨點為
  `47f051a3`（wt-k03-d）；其後 K05-FIX 落地 `47c1d769`＝本切片 base——**以 47c1d769 為準**，
  K06_PLAN §1/§8 之 `e00ff9e2`／`production_routes.py:512` 等舊錨點作廢（:512 現行用途已變，
  導演欄位白名單現行位置以代碼實查為準，不在本規格復述过期行号）。
- K02/K03 delta（script/storyboard/retry/首幀＋槽位/bundle/註冊表/授權）**不含 timeline/audio/TTS**
  → K06 音訊/字幕/EDL 缺口未被填補、無重複開發（K06_PLAN_QA §1 判定，本切片沿用於實作）。

## 1. K06↔K07 歸屬（K06_PLAN_QA 校正 4——一行边界）

**K06＝本機接頭／字幕同步／語言切換（資料與時間軸）；K07＝雲端/多 provider 的 TTS/ASR adapter 與路由；`local_tts_asr` 僅 K06 直接用、K07 可透過 adapter 包；K06 不另立 generation job、K07 不重做 timeline/audio 混音。**

## 2. 依賴政策（K06_PLAN_QA 校正 3）

**零新第三方依賴**（除 Chief 核准的 libass/Whisper 等——本切片**未**引入任何第三方，僅 Python 標準庫）。
K06-C 交換層（timeline_exchange.py）不依賴 opentimelineio（不允许、未引入）——OTIO 互通以
schema-flavored JSON 近似，真 opentimelineio round-trip 列 UNVERIFIED（見 OTIO_EDL_COMPAT_SPEC.md）。

## 3. 測試層級（K06_PLAN_QA 校正 2）

- **L1–L4＝K06 自身新測試**（非舊 VERA 雙次 PASS 充數）：
  - L1 Timebase/frame 精度：K06-A `test_k06_timeline_engine.py`（22 passed：整數幀＋有理數 FPS、
    23.976/29.97 零漂移、鎖定軌拒止、Cut/Split/Trim/Ripple/Slide、undo/redo＋digest）。
  - L2 mixer/ducking/fade＋字幕：K06-B `test_k06_audio_post.py`（22 passed：evaluate_gain_db
    線性內插/永不拋錯、smoothstep fade、auto-ducking＋鎖定保護、beat grid/snap、SRT/VTT 往返、
    非法時間戳拒止）。
  - L3 EDL 匯出/匯入往返：K06-C `test_k06_timeline_exchange.py`（本切片：CMX 3600 NDF
    export→parse→re-export 事件区恒等、TC↔frame 精確、OTIO-flavored JSON 往返、誠實相容報告）。
  - L4 整合：K06-A/B/C 三引擎同 tree 共存（零耦合：交換層純 dict 進出、不 import 引擎）。
- **L5 GATED NOT RUN**：實際算圖/音訊合成需 GPU/實機核准＋經 gpu_mutex 取鎖——**NOT RUN**，
  不以 mock 冒充（K06_PLAN_QA 校正 2-②）。
- 既有測試錨點更正：`test_timeline_edit_ops.py` **不存在**（K06_PLAN_QA §1 實搜）；timeline
  編輯操作之既有證據＝`test_uni07_stage4_writeback.py`（ripple/slide/copy-paste case）。

## 4. 本切片交付（K06-C）

- `backend/app/services/timeline_exchange.py`：CMX 3600 EDL（NDF）匯出/解析＋OTIO-flavored JSON
  匯出/解析＋誠實相容報告（`lossless_interop_claimed=False`）。
- `docs/knife06_timeline/OTIO_EDL_COMPAT_SPEC.md`：交換格式規格＋相容矩陣。
- 禁碰核實：timeline_engine.py（K06-A）／audio_post_engine.py（K06-B）／ffmpeg_plan_compiler.py
  （唯讀確認：真 ffmpeg 編譯/渲染層，與交換層無重疊、未修改）／production_*／director_core/*／
  mcp_server.py 零觸碰。

## 5. 已知限制（如實）

1. EDL 僅 NDF（drop-frame 拒止）；EDL 無 fps metadata（parse 須呼叫端提供 timebase，預設 24/1）。
2. OTIO 互通為 schema-flavored 近似——真 opentimelineio/真 NLE 匯入 UNVERIFIED。
3. volume automation/auto-ducking/非標準轉場/調色節點/locked（EDL）/字幕 metadata/效果鏈
   無法經交換格式保留——見 OTIO_EDL_COMPAT_SPEC.md 相容矩陣（嚴禁宣稱無損互通）。
4. L5 實機算圖/音訊合成 GATED NOT RUN。
