import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { API_BASE } from '../api/client'
import { listStudioEngines, renderWithStudioEngine } from '../api/tools'
import { buildCodeVideoHandoff, canRenderCodeVideo, EXAMPLE_SEGMENTS, formatTimecode, makeCodeVideoPreview, moveSegment, segmentStarts } from '../lib/codeVideoWorkbench'
import type { CodeVideoEngine, CodeVideoVisual, ScienceSegment } from '../lib/codeVideoWorkbench'
import CodeVideoShotsPanel from '../features/code-video/CodeVideoShotsPanel'
import FreeResourcesPanel from '../features/code-video/FreeResourcesPanel'
import './codeVideo.css'

const engineNames = { remotion: 'Remotion', motion_canvas: 'Motion Canvas' }
// W4291：段落視覺自選（僅 Remotion 引擎；Motion Canvas 維持內部 kind 循環）。
const VISUAL_KEYS: CodeVideoVisual[] = ['accretion-disk', 'orbits', 'layers', 'aureole-lamp', 'prism-light', 'pulse-grid']
const VISUAL_LABELS: Record<CodeVideoVisual, string> = {
  'aureole-lamp': 'Aureole', 'prism-light': 'Prism', 'pulse-grid': 'Pulse Grid',
  'accretion-disk': '吸積盤粒子', orbits: '軌道暈光', layers: '光層漸隱',
}
const emptySegment = { title: '', seconds: 3, narration: '' }
// W4291：工作臺持久化（向導演台 localStorage 慣看齊）；重整不遺失腳本與設定。
const STORAGE_KEY = 'printfilm-code-video-v1'

const errors: Record<string, string> = {
  ENGINE_UNAVAILABLE: '本機引擎無法執行，請確認工作台設定。',
  INPUT_INVALID: '引擎無法讀取這份腳本，請檢查段落格式。',
  VERSION_MISMATCH: '本機引擎版本與工作台規格不符。',
  OUTPUT_INCOMPLETE: '引擎未產出完整影片。',
  OUTPUT_MISMATCH: '影片規格與分鏡設定不符。',
}

type SavedWorkbench = { topic: string; segments: ScienceSegment[]; engine: string }

function loadSaved(): SavedWorkbench | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<SavedWorkbench>
    if (typeof parsed.topic !== 'string' || !Array.isArray(parsed.segments)) return null
    if (parsed.segments.length < 1 || parsed.segments.length > 8) return null
    const segments = parsed.segments.map((s) => ({
      title: typeof s?.title === 'string' ? s.title : '',
      seconds: typeof s?.seconds === 'number' ? s.seconds : 3,
      narration: typeof s?.narration === 'string' ? s.narration : '',
      ...(typeof s?.visual === 'string' ? { visual: s.visual as CodeVideoVisual } : {}),
    }))
    return { topic: parsed.topic, segments, engine: typeof parsed.engine === 'string' ? parsed.engine : '' }
  } catch {
    return null
  }
}

function triggerDownload(url: string, name: string) {
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
}

export default function CodeVideoPage() {
  const [engines, setEngines] = useState<CodeVideoEngine[]>([])
  const [engine, setEngine] = useState<CodeVideoEngine | ''>('')
  const [loading, setLoading] = useState(true)
  const [topic, setTopic] = useState('')
  const [segments, setSegments] = useState<ScienceSegment[]>([{ ...emptySegment }])
  const [preview, setPreview] = useState<ReturnType<typeof makeCodeVideoPreview>>(null)
  const [confirmed, setConfirmed] = useState<typeof preview>(null)
  const [busy, setBusy] = useState(false)
  const rendering = useRef(false)
  const [message, setMessage] = useState('')
  const [previewUrl, setPreviewUrl] = useState('')

  // W4291：重整還原上次工作臺（腳本、段落、引擎）；引擎僅在可用清單內時套用。
  useEffect(() => {
    const saved = loadSaved()
    if (saved) {
      setTopic(saved.topic)
      setSegments(saved.segments)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    listStudioEngines(controller.signal).then((items) => {
      if (controller.signal.aborted) return
      const available = items.map(({ id }) => id).filter(
        (id): id is CodeVideoEngine => id === 'remotion' || id === 'motion_canvas',
      )
      setEngines(available)
      const saved = loadSaved()
      const preferred = saved && available.includes(saved.engine as CodeVideoEngine) ? saved.engine as CodeVideoEngine : available[0]
      setEngine(preferred ?? '')
    }).catch(() => {
      if (!controller.signal.aborted) setMessage('無法讀取本機引擎。請確認站內服務可用。')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ topic, segments, engine }))
    } catch { /* 無 localStorage：只在本次生效 */ }
  }, [topic, segments, engine])

  function invalidate() {
    setPreview(null)
    setConfirmed(null)
    setPreviewUrl('')
    setMessage('')
  }

  function update(index: number, change: Partial<ScienceSegment>) {
    invalidate()
    setSegments((current) => current.map((segment, i) => i === index ? { ...segment, ...change } : segment))
  }

  function reorder(index: number, direction: number) {
    invalidate()
    setSegments((current) => moveSegment(current, index, direction))
  }

  function createPreview() {
    if (incompatibleVisual) return
    invalidate()
    const next = engine ? makeCodeVideoPreview(engine, topic, segments) : null
    if (next) setPreview(next)
    else setMessage('請填寫主題、各段標題及旁白，每段 1–15 秒，總長最多 60 秒。')
  }

  async function render() {
    if (!preview || !canRenderCodeVideo(preview, confirmed, busy) || rendering.current) return
    rendering.current = true
    setBusy(true)
    setMessage('')
    setPreviewUrl('')
    try {
      const result = await renderWithStudioEngine(preview.payload)
      if (!result.ok) {
        const detail = result.code && Object.hasOwn(errors, result.code) ? errors[result.code] : '渲染失敗，請重試。'
        setMessage(detail)
      } else if (result.preview_url && /^\/static\/generated\/code_video\/[a-f0-9]{32}\.mp4$/.test(result.preview_url)) {
        setPreviewUrl(API_BASE + result.preview_url)
      } else {
        setMessage('渲染已完成，但影片預覽目前無法開啟。')
      }
    } catch {
      setMessage('無法完成渲染，請檢查站內服務後重試。')
    } finally {
      rendering.current = false
      setBusy(false)
    }
  }

  // W4291：把成片包成 CutPilot 母帶交接契約（SHA-256 用戶端计算；master.mp4＋cutpilot_handoff.json 同目錄交付）。
  async function exportHandoff() {
    if (!preview || !previewUrl) return
    try {
      const blob = await (await fetch(previewUrl)).blob()
      const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
      const sha256 = [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
      const handoffDoc = buildCodeVideoHandoff({
        topic: preview.topic,
        engineId: preview.payload.engine_id as CodeVideoEngine,
        segments: preview.segments,
        sha256,
      })
      const jsonBlob = new Blob([JSON.stringify(handoffDoc, null, 2)], { type: 'application/json' })
      const jsonUrl = URL.createObjectURL(jsonBlob)
      triggerDownload(jsonUrl, 'cutpilot_handoff.json')
      triggerDownload(previewUrl, 'master.mp4')
      window.setTimeout(() => URL.revokeObjectURL(jsonUrl), 10_000)
      setMessage('母帶交接包已下載：把 master.mp4 與 cutpilot_handoff.json 放在同一目錄，即可交給 CutPilot。')
    } catch {
      setMessage('交接包匯出失敗，請重新渲染後再試。')
    }
  }

  const incompatibleVisual = engine === 'motion_canvas' && segments.some(({ visual }) => visual)
  const starts = preview ? segmentStarts(preview.segments) : []

  return <main className="pf-code-video">
    <Link to="/">返回首頁</Link>
    <h1>程式碼生影片</h1>
    <fieldset disabled={busy}>
      <legend>1. 編輯科普腳本</legend>
      <label>本機引擎<select value={engine} onChange={(event) => {
        invalidate(); setEngine(event.target.value as CodeVideoEngine)
      }}>
        {engines.length === 0 && <option value="">{loading ? '讀取中…' : '沒有可用引擎'}</option>}
        {engines.map((id) => <option key={id} value={id}>{engineNames[id]}</option>)}
      </select></label>
      {!loading && !engines.includes('motion_canvas') && <p>Motion Canvas 不可用，請確認本機專案與分鏡規格已配置。</p>}
      {incompatibleVisual && <p role="alert">Motion Canvas 不支援自訂視覺。請選擇 Remotion，或在 Remotion 清除自訂視覺後再切回。</p>}
      <label>科普主題<input maxLength={100} value={topic} onChange={(event) => {
        invalidate(); setTopic(event.target.value)
      }} /></label>
      <button type="button" onClick={() => {
        invalidate(); setTopic('黑洞是什麼？'); setSegments(EXAMPLE_SEGMENTS.map((s) => ({ ...s })))
      }}>填入範例</button>
      {segments.map((segment, i) => <fieldset key={i}>
        <legend>第 {i + 1} 段{engine === 'remotion' && segment.visual ? ` · ${VISUAL_LABELS[segment.visual]}` : ''}</legend>
        <label>標題<input maxLength={100} value={segment.title} onChange={(e) => update(i, { title: e.target.value })} /></label>
        <label>秒數<input type="number" min={1} max={15} value={segment.seconds || ''} onChange={(e) => update(i, { seconds: Number(e.target.value) })} /></label>
        <label>旁白／字幕<textarea rows={3} maxLength={500} value={segment.narration}
          onChange={(e) => update(i, { narration: e.target.value })} /></label>
        {engine === 'remotion' && <label>視覺<select value={segment.visual ?? ''} onChange={(e) => update(i, {
          visual: (e.target.value || undefined) as CodeVideoVisual | undefined,
        })}>
          <option value="">預設（自動循環）</option>
          {VISUAL_KEYS.map((key) => <option key={key} value={key}>{VISUAL_LABELS[key]}</option>)}
        </select></label>}
        <div className="cv-controls">
          <button type="button" aria-label={`第 ${i + 1} 段上移`} disabled={i === 0} onClick={() => reorder(i, -1)}>↑ 上移</button>
          <button type="button" aria-label={`第 ${i + 1} 段下移`} disabled={i === segments.length - 1} onClick={() => reorder(i, 1)}>↓ 下移</button>
          {segments.length > 1 && <button type="button" onClick={() => {
            invalidate(); setSegments(segments.filter((_, index) => index !== i))
          }}>移除第 {i + 1} 段</button>}
        </div>
      </fieldset>)}
      <div className="cv-controls">
        <button type="button" disabled={segments.length >= 8} onClick={() => {
          invalidate(); setSegments([...segments, { ...emptySegment }])
        }}>新增段落</button>
        <button type="button" disabled={!engine || incompatibleVisual} onClick={createPreview}>預覽腳本與分鏡</button>
      </div>
    </fieldset>
    {preview && <section>
      <h2>2. 腳本與分鏡預覽</h2>
      <p>{preview.topic} · {engineNames[preview.payload.engine_id]} · {preview.duration} 秒 · {preview.dimensions.width} × {preview.dimensions.height}</p>
      {preview.payload.engine_id === 'motion_canvas' && <p>Motion Canvas 此流程渲染圖形分鏡，旁白文字保留於預覽卡。</p>}
      <ol>{preview.segments.map((segment, i) => <li key={i}>
        <h3>{segment.title} · {segment.seconds} 秒 · {formatTimecode(starts[i])}–{formatTimecode(starts[i] + segment.seconds)}</h3>
        <p>{segment.narration}</p>
      </li>)}</ol>
      <label><input type="checkbox" disabled={busy} checked={confirmed === preview}
        onChange={(e) => setConfirmed(e.target.checked ? preview : null)} />確認無誤</label>
      <h2>3. 渲染成片</h2>
      <button type="button" disabled={!canRenderCodeVideo(preview, confirmed, busy)} onClick={() => void render()}>
        {busy ? '正在渲染…' : '開始渲染成片'}
      </button>
    </section>}
    {message && <p role="alert">{message}</p>}
    {previewUrl && <section>
      <video controls src={previewUrl} preload="metadata" />
      <a href={previewUrl} download="science-video.mp4">下載 MP4</a>
      <button type="button" onClick={() => void exportHandoff()}>匯出 CutPilot 母帶交接包</button>
    </section>}
    {/* W4371：逐鏡精修（僅 Remotion）：點鏡→靜幀→改時間點／相機→只重算該鏡→重新串接。 */}
    {engine === 'remotion' && <CodeVideoShotsPanel topic={topic} segments={segments} />}
    <FreeResourcesPanel />
  </main>
}