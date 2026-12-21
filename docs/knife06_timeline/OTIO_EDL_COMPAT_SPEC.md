# OTIO_EDL_COMPAT_SPEC｜K06-C 時間軸交換格式與相容矩陣

- 日期：2026-12-21｜切片：FILMPRINT-K06-C-EDL-EXCHANGE-R3｜實作：`backend/app/services/timeline_exchange.py`
- **嚴禁宣稱無損互通無證據**：本規格之「可保留」僅指**純 Python 自測往返**（EDL export→parse→
  re-export 事件区恒等；OTIO-flavored JSON export→parse 結構往返）；真 opentimelineio round-trip
  與真 NLE（Premiere/Resolve/Avid）匯入皆 **UNVERIFIED**。

## 1. timeline_dict schema（交換層唯一輸入）

```python
{
  "name": str,                                  # 非空
  "timebase": {"fps_num": int, "fps_den": int}, # 正有理數；24/25/30、24000/1001、30000/1001、60000/1001
  "tracks": [{"track_id": str,                  # 唯一非空
              "kind": "video"|"audio",          # EDL 用；video→video、其餘→audio
              "name": str,
              "locked": bool,                   # 預設 False
              "track_type": str|None,           # K06-FIX-BRIDGE：引擎原軌型（video/dialogue/
                                                #   music/sfx/subtitle）；選填、驗證後完整保留
              "clips": [{"clip_id": str,        # 全域唯一非空
                         "source": str,         # reel／media 識別（非空）
                         "name": str,           # clip 名（EDL * FROM CLIP NAME）
                         "start_frame": int,    # >=0，時間軸位置（整數幀）
                         "duration_frames": int,# >0
                         "source_in_frame": int,# >=0，預設 0
                         "source_out_frame": int|None}]}  # None→in+duration；给定時須 > in
}
```
驗證 fail-closed（ExchangeError：TIMELINE_INVALID*）。與 K06-A timeline_engine／K06-B
audio_post_engine **零耦合**（不 import、純 dict）。

**產品級橋（K06-FIX-BRIDGE 條件 1）**：`timeline_to_exchange_dict(timeline, sources: Mapping[clip_id, reel])`
——`timeline` 為 timeline_engine.Timeline（duck typing，零 import）。**Fail-closed**：每個 clip
必須在 `sources` 中有非空白 source，否則 `TimelineExchangeError(code="EXCHANGE_MISSING_SOURCE")`；
**不得預設假 reel**。輸出含 `track_type`（引擎原軌型完整帶入；EDL 仍只用 `kind`）。引擎 Track
無 name 欄位→track name 以 track_id 充（如實）。

## 2. CMX 3600 EDL（NDF）

```
TITLE: <name>
FCM: NON-DROP FRAME

001  <reel>  <trackcol>  C  <src_in> <src_out> <rec_in> <rec_out>
* FROM CLIP NAME: <clip name>
```
- 事件編號跨軌连续（001…）；trackcol：video→`V`（單軌）/`V2`…；audio→`A1`/`A2`…（依軌序）。
- transition 一律 `C`（cut）；非標準轉場無法承載（見 §4）。
- 時間碼 `HH:MM:SS:FF`，**non-drop-frame**；FF 欄 nominal_tc_fps=floor(fps+1/2)
  （24000/1001→24、30000/1001→30）；小時欄不進位。
- `parse_cmx3600_edl(text, *, fps_num: int, fps_den: int)`：**EDL 無 fps metadata**→呼叫端
  **必須**提供 timebase（K06-FIX-BRIDGE 條件 2：fps 改必填、無預設——原預設 24 曾使 29.97
  時間軸靜默錯算；不傳→TypeError）；FCM 非 NON-DROP FRAME→拒止（EDL_DROP_FRAME_UNSUPPORTED）；
  非法事件行/FCM 缺/out<=in→ExchangeError（EDL_INVALID*）。
- `export_edl_from_events(events)`：事件区回匯（往返一致性用；不含 TITLE 行）。
- **匯出文字安全（K06-FIX-EDL-SANITIZE；fail-closed、不靜默改寫）**：兩個匯出入口
  （`export_cmx3600_edl`／`export_edl_from_events`）對所有寫入 EDL 行的文字欄位
  （timeline name／clip name／source／事件欄位）拒绝換行（`\r`/`\n`）與 ASCII 控制字元
  （ord<32 或 127）→ `TimelineExchangeError(EDL_UNSAFE_TEXT)`（防換行注入假事件）；
  source（reel）另拒绝任何空白字元 → `EDL_INVALID_SOURCE`（事件行欄位以空白分隔，
  含空格會造成匯出後自己 parse 不回）。

## 3. OTIO-compatible JSON（純 Python，OTIO-schema-flavored）

結構（schema 名稱為工單指定）：
```
timeline: Timeline.1 {name, global_start_time: RationalTime.1, stacks:[Stack.1{tracks:[...]}]}
track:    Track.1    {name, kind: Video|Audio, enabled, locked, metadata.track_id, clips:[...]}
clip:     Clip.2     {name, media_reference.target_url, source_range:{start_time,duration},
                      trimmed_range:{start_time,duration}, metadata.clip_id}
RationalTime.1 {value: <frame 數 float>, rate: <fps float>}   # frame-accurate
```
- `parse_otio_json` 還原 timeline_dict（name/timebase/tracks/clips/locked 全保留；locked 僅
  OTIO 路徑可承載——EDL 無 lock 概念）。
- **track_type 承載（K06-FIX-BRIDGE 條件 1）**：`export_otio_json` 把引擎原軌型寫入
  `Track.1.metadata.filmprint_track_type`（track_id 旁）；`parse_otio_json` 還原各軌
  `track_type`（讀自 metadata.filmprint_track_type，缺則 None）——dialogue/music/sfx/subtitle
  不再被折成 audio。
- rate→有理數還原：整數率直接；24000/1001、30000/1001、**60000/1001（59.94，K06-FIX-BRIDGE
  條件 2 新增）** pull-down 還原（比對容差 1e-4——字面 59.94 亦還原 60000/1001，|59.94−60000/1001|
  ≈6e-5，如實揭露）；其他率防御性 round(rate*1000)/1000（如實降精度）。
- **真 opentimelineio round-trip UNVERIFIED**（套件不允许引入）——本層為 schema-flavored 近似，
  不以自測冒充第三方互通。
- **range 假設（K06-C QA O3；K06-D 加註）**：`parse_otio_json` 以 `source_range.duration` 作為
  `duration_frames`、`trimmed_range` 僅取 `start_time` 作為 `start_frame`，**不讀取／不比對
  `trimmed_range.duration`**。本層自製格式兩者恒等（export 同源），故往返無誤；若外入手寫 OTIO
  的 `trimmed_range.duration != source_range.duration`，本層以 source_range 為準（可能與真 OTIO
  consumer 語意不同）——非自製輸入屬 §5 UNVERIFIED 範圍。

## 4. 相容矩陣（誠實——`build_exchange_compatibility_report` 同源）

| 項目 | CMX 3600 EDL | OTIO-flavored JSON | 真 NLE 匯入 |
|---|---|---|---|
| clips／in/out frames（整數幀） | ✓（TC 精確往返） | ✓（RationalTime） | UNVERIFIED |
| timebase | ✗（無 fps metadata；parse 須提供） | ✓（rate） | UNVERIFIED |
| track name／id／kind | ✓（name 間接；id 無欄位） | ✓ | UNVERIFIED |
| locked | ✗（無 lock 概念） | ✓（Track.locked） | UNVERIFIED |
| volume automation 曲線 | ✗ | ✗（本交換層未映射 effect 鏈） | — |
| auto-ducking envelope | ✗ | ✗ | — |
| 非標準轉場 | ✗（僅 CMX C/D/W 代碼） | ✗ | — |
| color grading 節點 | ✗ | ✗ | — |
| drop-frame timecode | ✗（僅 NDF） | ✗ | — |
| 字幕/speaker/lang | ✗（非 EDL 一部分；屬 K06-B 字幕引擎） | ✗ | — |
| effects/filters/generators | ✗ | ✗ | — |

**lossless_interop_claimed = False**（報告常數；任何「無損互通」宣稱須先補真 opentimelineio/
真 NLE 證據，目前無）。

## 5. 未驗證項（如實）

1. 真 opentimelineio round-trip（套件不允许）。
2. 真 NLE（Premiere/Resolve/Avid）匯入 EDL/OTIO 的實際行为。
3. drop-frame timecode 語意（未實作）。
4. L5 實機算圖/音訊合成（GATED NOT RUN；需 GPU/實機核准）。
5. OTIO-flavored JSON 對真 OTIO consumer（如 otioio CLI、NLE OTIO import）之欄位级相容——
   本層僅保證純 Python 往返與 schema 名稱对齐。
