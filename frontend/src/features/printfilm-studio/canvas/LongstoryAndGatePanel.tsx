/**
 * LongstoryAndGatePanel — 導演台進化整合面板（W401）：
 * 1) 長篇接力（4–15s Motion-Context Latent Relay）控制列：接力連拍開關、段長設定、尾幀銜接（tail_first）、上下文槽位狀態
 * 2) 角色 9 圖參考鎖定（MAX_REF_IMAGES=9；槽位 0–2 主圖、3–8 輔助圖；N/9 計數與上傳／移除互動）
 * 3) IndexTTS 配音（後端 VOICES 三值）+ 估算時間軸／MV 歌詞預覽
 *    （FP180-FE4-FIX1：自訂情感無後端參數已移除——拼進 prompt 會被 TTS 唸出來；
 *    時間軸總長以試聽音訊實際長度為準，未載入時不顯示秒數，移除 lines.length*4 憑空總時長）
 * 4) 5090 video_gate 單卡排隊狀態燈：輪詢 + 手動刷新 GET /api/printfilm-studio/gpu-gate/status（失敗安全降級為「待機」，不報紅錯）
 *
 * 範圍說明：接力／參考槽位暫存於本機元件狀態；GPU 閘門唯讀查詢；
 * TTS 試聽經 toolsApi audio 真生成預覽音訊（計費行為由後端處理）。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { CharacterLockAndQcPanel } from '../production/CharacterLockAndQcPanel'
import { MvBeatAndRelayPanel } from '../production/MvBeatAndRelayPanel'
import { resolveToolMediaUrl, runStudioTool, type ToolRunPayload } from '../../../api/tools.ts'

export type RelayContextSlotState = 'filled' | 'empty' | 'reserved'

export interface RelayConfig {
  enabled: boolean
  /** 單段長度（秒），限 4–15s */
  segmentSec: number
  /** 尾幀銜接：以上一段末幀作為下段首幀參考 */
  tailFirst: boolean
}

export interface ReferenceSlot {
  index: number
  name: string
}

export interface TtsVoiceOption {
  id: string
  label: string
}

export interface AsrPreviewLine {
  index: number
  text: string
}

export type GpuGateState = 'idle' | 'running' | 'queued' | 'standby'

export interface GpuGateStatus {
  state: GpuGateState
  queued: number
}

const RELAY_CONTEXT_SLOT_LABELS: readonly string[] = [
  '上段尾幀 Latent',
  '上段運動向量',
  '角色錨定',
  '場景錨定',
]

/**
 * 後端音色清單（镜像 backend/app/services/studio_generation.py:23 的 VOICES——
 * 唯讀對照，後端檔不改）。FP180-FE4-FIX1 缺口1：旧前端值 preset-female/
 * preset-male/custom-emotion 不在後端清單，送出去必被拒「不支持的音色」。
 */
export const BACKEND_TTS_VOICES: readonly TtsVoiceOption[] = [
  { id: 'narrator_calm', label: '冷靜旁白（後端預設）' },
  { id: 'warm_storyteller', label: '溫暖說書' },
  { id: 'teacher_clear', label: '清晰教師' },
]

const GPU_GATE_ENDPOINT = '/api/printfilm-studio/gpu-gate/status'
const GPU_GATE_POLL_MS = 15000

const styles: Record<string, CSSProperties> = {
  root: { display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 2px' },
  tabbar: { display: 'flex', gap: 6, flexWrap: 'wrap' },
  tab: { border: '1px solid #8886', borderRadius: 6, padding: '4px 10px', background: 'transparent', cursor: 'pointer', fontSize: 13 },
  tabActive: { background: '#4a6cf7', borderColor: '#4a6cf7', color: '#fff' },
  card: { border: '1px solid #8884', borderRadius: 8, padding: 10, display: 'flex', flexDirection: 'column', gap: 8, fontSize: 13 },
  row: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
  slotGrid: { display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 6 },
  slot: { border: '1px dashed #8886', borderRadius: 6, padding: '6px 8px', display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 },
  slotFilled: { borderStyle: 'solid' },
  badge: { borderRadius: 999, padding: '1px 8px', fontSize: 12, border: '1px solid #8886' },
}

function clampSegment(value: number): number {
  if (!Number.isFinite(value)) return 8
  return Math.min(15, Math.max(4, value))
}

function parseGpuGate(data: unknown): GpuGateStatus {
  const record = typeof data === 'object' && data !== null ? (data as Record<string, unknown>) : {}
  const rawState = typeof record['state'] === 'string' ? record['state'].toLowerCase() : ''
  const queuedRaw = record['queued']
  const queued = typeof queuedRaw === 'number' && Number.isFinite(queuedRaw) ? Math.max(0, Math.floor(queuedRaw)) : 0
  if (rawState === 'queued' || rawState === 'queue') return { state: 'queued', queued }
  if (rawState === 'running' || rawState === 'generating' || rawState === 'busy') return { state: 'running', queued }
  if (rawState === 'idle' || rawState === 'free') return { state: 'idle', queued }
  return { state: 'standby', queued }
}

function gateLabel(status: GpuGateStatus): string {
  switch (status.state) {
    case 'idle': return '空閒'
    case 'running': return '生成中'
    case 'queued': return `排隊中 ${status.queued} 項`
    default: return '待機'
  }
}

function gateColor(state: GpuGateState): string {
  switch (state) {
    case 'idle': return '#2e7d32'
    case 'running': return '#ef6c00'
    case 'queued': return '#1565c0'
    default: return '#757575'
  }
}

function Switch({ on, label, onChange }: { on: boolean; label: string; onChange: (next: boolean) => void }) {
  return (
    <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} />
      <span>{label}</span>
    </label>
  )
}

function ContextSlotBadge({ label, state }: { label: string; state: RelayContextSlotState }) {
  const text = state === 'filled' ? '已填' : state === 'reserved' ? '保留' : '空'
  const background = state === 'filled' ? '#2e7d3218' : state === 'reserved' ? '#8888' : 'transparent'
  return (
    <span style={{ ...styles.badge, background }}>
      <b>{label}</b> · {text}
    </span>
  )
}

/** 1) 長篇接力控制列 */
function RelayControls() {
  const [config, setConfig] = useState<RelayConfig>({ enabled: false, segmentSec: 8, tailFirst: true })
  const slots = useMemo<RelayContextSlotState[]>(() => [
    config.enabled ? 'filled' : 'empty',
    config.enabled && config.tailFirst ? 'filled' : 'empty',
    'reserved',
    'reserved',
  ], [config.enabled, config.tailFirst])
  const filled = slots.filter((state) => state === 'filled').length
  const reserved = slots.filter((state) => state === 'reserved').length
  return (
    <>
      <div style={styles.row}>
        <Switch on={config.enabled} label="接力連拍（Motion-Context Latent Relay）" onChange={(enabled) => setConfig((prev) => ({ ...prev, enabled }))} />
        <Switch on={config.tailFirst} label="尾幀銜接（tail_first）" onChange={(tailFirst) => setConfig((prev) => ({ ...prev, tailFirst }))} />
      </div>
      <label style={styles.row}>
        段長（4–15s）
        <input
          type="range"
          min={4}
          max={15}
          step={0.5}
          value={config.segmentSec}
          onChange={(e) => setConfig((prev) => ({ ...prev, segmentSec: clampSegment(Number(e.target.value)) }))}
        />
        <b>{config.segmentSec}s</b>
      </label>
      <div style={styles.row}>
        {RELAY_CONTEXT_SLOT_LABELS.map((label, index) => (
          <ContextSlotBadge key={label} label={label} state={slots[index] ?? 'empty'} />
        ))}
      </div>
      <p style={{ margin: 0 }}>上下文槽位：已填 {filled}/4 · 保留 {reserved}/4（後端接力契約就緒後於此接線）</p>
    </>
  )
}

/** 2) 角色 9 圖參考鎖定面板（0–2 主圖 / 3–8 輔助圖） */
function ReferencesPanel() {
  const [slots, setSlots] = useState<readonly (ReferenceSlot | null)[]>(() => Array.from({ length: 9 }, () => null))
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const used = slots.filter((slot) => slot !== null).length

  const uploadToNextFree = (files: FileList | null) => {
    if (!files || files.length === 0) return
    setSlots((prev) => {
      const next = [...prev]
      let cursor = 0
      for (let index = 0; index < next.length && cursor < files.length; index += 1) {
        const file = files[cursor]
        if (next[index] === null && file) {
          next[index] = { index, name: file.name }
          cursor += 1
        }
      }
      return next
    })
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const removeSlot = (index: number) => {
    setSlots((prev) => prev.map((slot, i) => (i === index ? null : slot)))
  }

  return (
    <>
      <p style={{ margin: 0 }}>已上傳 <b>{used}/9</b>（槽位 0–2 主圖 · 3–8 輔助圖；MAX_REF_IMAGES=9）</p>
      <div style={styles.slotGrid}>
        {slots.map((slot, index) => (
          <div key={index} style={{ ...styles.slot, ...(slot ? styles.slotFilled : {}) }}>
            <b>#{index} · {index <= 2 ? '主圖' : '輔助圖'}</b>
            <span>{slot ? slot.name : '空槽'}</span>
            {slot && <button type="button" onClick={() => removeSlot(index)}>移除</button>}
          </div>
        ))}
      </div>
      <input ref={fileInputRef} type="file" multiple accept="image/*" aria-label="上傳參考圖（依序填入空槽）" onChange={(e) => uploadToNextFree(e.target.files)} />
    </>
  )
}

/**
 * 估算時間軸：依每行字元數比例分配**已知**總時長，連續不重疊。
 * FP180-FE4-FIX1 缺口2：總時長只来自試聽音訊實際長度（onLoadedMetadata duration）；
 * 未知時 UI 不顯示秒數——旧版 lines.length*4 憑空總時長已移除。
 */
export interface AsrTimelineCue extends AsrPreviewLine {
  start: number
  end: number
}

export function buildAsrTimeline(lines: readonly AsrPreviewLine[], totalSec: number): AsrTimelineCue[] {
  if (!lines.length || !(totalSec > 0)) return []
  const weights = lines.map((line) => Math.max(1, line.text.trim().length))
  const totalWeight = weights.reduce((sum, weight) => sum + weight, 0)
  let cursor = 0
  return lines.map((line, position) => {
    const end = position === lines.length - 1 ? totalSec : cursor + (totalSec * weights[position]) / totalWeight
    const cue = { ...line, start: cursor, end }
    cursor = end
    return cue
  })
}

/**
 * TTS 試聽 payload（FP180-FE4-FIX1 缺口1/3）：
 * - voiceId 必須在後端 VOICES 清單，否则 throw（fail-closed；旧前端值绝不再送出）；
 * - custom-emotion 不再拼進 prompt（後端無情感參數；拼進去的字 TTS 會直接唸出來）
 *   ——旧签名第三參數 customEmotion 已移除。
 */
export function previewAudioPayload(voiceId: string, text: string): ToolRunPayload {
  const backendIds = BACKEND_TTS_VOICES.map((option) => option.id)
  if (!backendIds.includes(voiceId)) {
    throw new Error(`不支持的音色：${voiceId}（後端 VOICES：${backendIds.join('、')}）`)
  }
  return { toolId: 'audio', prompt: text.trim(), voice: voiceId }
}

/** 3) IndexTTS 配音（後端 VOICES）+ 估算時間軸／MV 歌詞預覽（試聽走 toolsApi audio 真生成） */
function TtsAsrPanel() {
  const [voiceId, setVoiceId] = useState('narrator_calm')
  const [lyrics, setLyrics] = useState('')
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewFor, setPreviewFor] = useState('')
  const [audioDuration, setAudioDuration] = useState<number | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewError, setPreviewError] = useState('')
  const seqRef = useRef(0)
  const lines = useMemo<AsrPreviewLine[]>(
    () => lyrics
      .split('\n')
      .map((text, index) => ({ index: index + 1, text }))
      .filter((line) => line.text.trim().length > 0),
    [lyrics],
  )
  // FIX2（P2/Q8）：預覽音訊與時長綁定（歌詞,音色）指紋——內容或聲線變動即過期：
  // 秒數隱藏、音訊控制停用、需重新預覽。總時長只来自試聽音訊實際長度
  // （onLoadedMetadata）；未載入/過期時 UI 不顯示秒數（不憑空造假總時長）。
  const currentKey = useMemo(
    () => JSON.stringify({ lyrics, voice: voiceId }),
    [lyrics, voiceId],
  )
  const previewStale = Boolean(previewUrl) && previewFor !== currentKey
  const effectiveDuration =
    !previewStale && audioDuration !== null ? audioDuration : null
  const timeline = useMemo(
    () => (effectiveDuration === null ? [] : buildAsrTimeline(lines, effectiveDuration)),
    [lines, effectiveDuration],
  )
  const displayCues: AsrTimelineCue[] = effectiveDuration !== null
    ? timeline
    : lines.map((line) => ({ ...line, start: 0, end: 0 }))

  const playPreview = async () => {
    if (!lyrics.trim()) {
      setPreviewError('請先輸入歌詞／逐字稿')
      return
    }
    // FIX2（P2 飛行中守衛）：序號＋指紋——過期請求的結果丟棄，不得以旧文字/
    // 旧音色的音訊或其時長覆蓋目前狀態。
    seqRef.current += 1
    const mySeq = seqRef.current
    const keyAtStart = currentKey
    setPreviewBusy(true)
    setPreviewError('')
    try {
      const result = await runStudioTool(previewAudioPayload(voiceId, lyrics))
      if (mySeq !== seqRef.current) return // 已被更新的請求取代：丟棄
      const url = resolveToolMediaUrl(result.preview_url || result.urls?.[0] || '')
      if (!url) throw new Error('未回傳音訊位址')
      setPreviewUrl(url)
      setPreviewFor(keyAtStart)
      setAudioDuration(null) // 新音訊：等實際時長載入後才顯示秒數
    } catch {
      if (mySeq === seqRef.current) setPreviewError('配音試聽產生失敗，請稍後重試')
    } finally {
      if (mySeq === seqRef.current) setPreviewBusy(false)
    }
  }


  return (
    <>
      <label style={styles.row}>
        IndexTTS 音色（後端 VOICES）
        <select value={voiceId} onChange={(e) => setVoiceId(e.target.value)}>
          {BACKEND_TTS_VOICES.map((option) => (
            <option key={option.id} value={option.id}>{option.label}</option>
          ))}
        </select>
      </label>
      <label style={styles.row}>
        歌詞／逐字稿（每行一句，供估算時間軸與 MV 字幕預覽）
        <textarea rows={4} value={lyrics} onChange={(e) => setLyrics(e.target.value)} />
      </label>
      <div style={styles.row}>
        <button type="button" onClick={() => void playPreview()} disabled={previewBusy}>
          {previewBusy ? '產生中…' : '試聽配音'}
        </button>
        {previewError && <span role="alert">{previewError}</span>}
        {/* FIX2（P3 同向）：過期時停用音訊控制（隱藏元素）——旧音訊不得原生播放；
            重新「試聽配音」後恢復。Q9：只接受有限正數時長（NaN/Infinity 不生效）。 */}
        {previewUrl && !previewStale && (
          <audio
            src={previewUrl}
            controls
            aria-label="配音試聽音訊"
            onLoadedMetadata={(event) => {
              const seconds = event.currentTarget.duration
              setAudioDuration(Number.isFinite(seconds) && seconds > 0 ? seconds : null)
            }}
          />
        )}
        {previewStale && (
          <span role="status">預覽已過期（歌詞或音色變動），請重新「試聽配音」。</span>
        )}
      </div>
      {lines.length > 0 ? (
        <>
          <p style={{ margin: 0 }}>
            估算時間軸（依字數比例{effectiveDuration !== null
              ? `；總長 ${effectiveDuration.toFixed(1)}s＝試聽音訊實際長度`
              : previewStale
                ? '；預覽已過期——重新預覽並載入後才顯示秒數'
                : '；秒數待試聽音訊載入後顯示'}）
          </p>
          <ol style={{ margin: 0, paddingLeft: 20 }}>
            {displayCues.map((cue) => (
              <li key={cue.index}>
                <b>#{cue.index}</b>
                {effectiveDuration !== null ? ` · ${cue.start.toFixed(1)}s–${cue.end.toFixed(1)}s` : ''}
                {' · '}{cue.text}
              </li>
            ))}
          </ol>
        </>
      ) : (
        <p style={{ margin: 0 }}>尚無逐字／歌詞內容可預覽。</p>
      )}
    </>
  )
}

/** 4) 5090 video_gate 單卡排隊狀態燈（失敗安全降級「待機」） */
function GpuGatePanel() {
  const [status, setStatus] = useState<GpuGateStatus>({ state: 'standby', queued: 0 })
  const [checkedAt, setCheckedAt] = useState('')
  const [refreshing, setRefreshing] = useState(false)

  const load = useCallback(async () => {
    setRefreshing(true)
    try {
      const token = localStorage.getItem('token')
      const response = await fetch(GPU_GATE_ENDPOINT, {
        headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setStatus(parseGpuGate(await response.json()))
    } catch {
      // 失敗安全降級：顯示待機，不報紅錯
      setStatus({ state: 'standby', queued: 0 })
    } finally {
      setCheckedAt(new Date().toLocaleTimeString())
      setRefreshing(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => { void load() }, GPU_GATE_POLL_MS)
    return () => window.clearInterval(timer)
  }, [load])

  return (
    <>
      <div style={styles.row}>
        <span
          role="status"
          aria-live="polite"
          style={{ ...styles.badge, color: gateColor(status.state), borderColor: gateColor(status.state), fontWeight: 700 }}
        >
          ● {gateLabel(status)}
        </span>
        <button type="button" onClick={() => { void load() }} disabled={refreshing}>
          {refreshing ? '刷新中…' : '手動刷新'}
        </button>
        {checkedAt && <small>最後檢查：{checkedAt}（每 {Math.round(GPU_GATE_POLL_MS / 1000)}s 自動輪詢）</small>}
      </div>
      <p style={{ margin: 0 }}>查詢端點：GET {GPU_GATE_ENDPOINT}（唯讀；查詢失敗時顯示「待機」，不中斷導演台操作）</p>
    </>
  )
}

type PanelTab = 'relay' | 'refs' | 'tts' | 'gate' | 'identity' | 'mvbeat'

const TABS: readonly { id: PanelTab; label: string }[] = [
  { id: 'relay', label: '長篇接力' },
  { id: 'refs', label: '9 圖參考鎖定' },
  { id: 'tts', label: '配音／字幕' },
  { id: 'gate', label: 'GPU 閘門' },
  { id: 'identity', label: '角色定妝與 QC' },
  { id: 'mvbeat', label: 'MV 音樂段落＋接力' },
]

export function LongstoryAndGatePanel({ projectId }: { projectId?: number }) {
  const [tab, setTab] = useState<PanelTab>('relay')
  return (
    <div style={styles.root} data-project-id={projectId ?? ''}>
      <div role="tablist" aria-label="長篇接力與 GPU 閘門面板" style={styles.tabbar}>
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            style={{ ...styles.tab, ...(tab === item.id ? styles.tabActive : {}) }}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <div style={styles.card}>
        {tab === 'relay' && <RelayControls />}
        {tab === 'refs' && <ReferencesPanel />}
        {tab === 'tts' && <TtsAsrPanel />}
        {tab === 'gate' && <GpuGatePanel />}
        {tab === 'identity' && <CharacterLockAndQcPanel projectId={projectId} />}
        {tab === 'mvbeat' && <MvBeatAndRelayPanel projectId={projectId} />}
      </div>
    </div>
  )
}

export default LongstoryAndGatePanel
