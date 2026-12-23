/**
 * LongstoryAndGatePanel — 導演台進化整合面板（W401）：
 * 1) 長篇接力（4–15s Motion-Context Latent Relay）控制列：接力連拍開關、段長設定、尾幀銜接（tail_first）、上下文槽位狀態
 * 2) 角色 9 圖參考鎖定（MAX_REF_IMAGES=9；槽位 0–2 主圖、3–8 輔助圖；N/9 計數與上傳／移除互動）
 * 3) IndexTTS 配音 + ASR 逐字／MV 歌詞時間軸預覽（音色下拉，支援自訂情感）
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
  customEmotion?: boolean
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

const TTS_VOICES: readonly TtsVoiceOption[] = [
  { id: 'preset-female', label: '預設女聲' },
  { id: 'preset-male', label: '預設男聲' },
  { id: 'custom-emotion', label: '自訂情感…', customEmotion: true },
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

/** ASR 時間軸：依每行字元數比例分配總時長（估算），連續不重疊。 */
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

export function previewAudioPayload(voiceId: string, text: string, customEmotion = ''): ToolRunPayload {
  const trimmed = text.trim()
  const prompt = customEmotion.trim() ? `${trimmed}（情感：${customEmotion.trim()}）` : trimmed
  return { toolId: 'audio', prompt, voice: voiceId }
}

/** 3) IndexTTS 配音 + ASR 歌詞／字幕時間軸預覽（試聽走 toolsApi audio 真生成） */
function TtsAsrPanel() {
  const [voiceId, setVoiceId] = useState('preset-female')
  const [customEmotion, setCustomEmotion] = useState('')
  const [lyrics, setLyrics] = useState('')
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewBusy, setPreviewBusy] = useState(false)
  const [previewError, setPreviewError] = useState('')
  const lines = useMemo<AsrPreviewLine[]>(
    () => lyrics
      .split('\n')
      .map((text, index) => ({ index: index + 1, text }))
      .filter((line) => line.text.trim().length > 0),
    [lyrics],
  )
  const timeline = useMemo(() => buildAsrTimeline(lines, lines.length * 4), [lines])
  const voice = TTS_VOICES.find((option) => option.id === voiceId)

  const playPreview = async () => {
    if (!lyrics.trim()) {
      setPreviewError('請先輸入歌詞／逐字稿')
      return
    }
    setPreviewBusy(true)
    setPreviewError('')
    try {
      const result = await runStudioTool(previewAudioPayload(voiceId, lyrics, customEmotion))
      const url = resolveToolMediaUrl(result.preview_url || result.urls?.[0] || '')
      if (!url) throw new Error('未回傳音訊位址')
      setPreviewUrl(url)
    } catch {
      setPreviewError('配音試聽產生失敗，請稍後重試')
    } finally {
      setPreviewBusy(false)
    }
  }

  return (
    <>
      <label style={styles.row}>
        IndexTTS 音色
        <select value={voiceId} onChange={(e) => setVoiceId(e.target.value)}>
          {TTS_VOICES.map((option) => (
            <option key={option.id} value={option.id}>{option.label}</option>
          ))}
        </select>
        {voice?.customEmotion && (
          <input
            value={customEmotion}
            onChange={(e) => setCustomEmotion(e.target.value)}
            placeholder="自訂情感描述（例如：溫柔、低語）"
          />
        )}
      </label>
      <label style={styles.row}>
        歌詞／逐字稿（每行一句，供 ASR 時間軸與 MV 字幕預覽）
        <textarea rows={4} value={lyrics} onChange={(e) => setLyrics(e.target.value)} />
      </label>
      <div style={styles.row}>
        <button type="button" onClick={() => void playPreview()} disabled={previewBusy}>
          {previewBusy ? '產生中…' : '試聽配音'}
        </button>
        {previewError && <span role="alert">{previewError}</span>}
        {previewUrl && <audio src={previewUrl} controls aria-label="配音試聽音訊" />}
      </div>
      {timeline.length > 0 ? (
        <ol style={{ margin: 0, paddingLeft: 20 }}>
          {timeline.map((cue) => (
            <li key={cue.index}><b>#{cue.index}</b> · {cue.start}s–{cue.end}s · {cue.text}</li>
          ))}
        </ol>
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
