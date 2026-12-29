import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { API_BASE } from '../api/client'
import { listStudioEngines, renderWithStudioEngine } from '../api/tools'
import { canRenderCodeVideo, EXAMPLE_SEGMENTS, makeCodeVideoPreview } from '../lib/codeVideoWorkbench'
import type { CodeVideoEngine, ScienceSegment } from '../lib/codeVideoWorkbench'
import './codeVideo.css'

const engineNames = { remotion: 'Remotion', motion_canvas: 'Motion Canvas' }
const emptySegment = { title: '', seconds: 3, narration: '' }
const errors: Record<string, string> = {
  ENGINE_UNAVAILABLE: '本機引擎無法執行，請確認工作台設定。',
  INPUT_INVALID: '引擎無法讀取這份腳本，請檢查段落格式。',
  VERSION_MISMATCH: '本機引擎版本與工作台規格不符。',
  OUTPUT_INCOMPLETE: '引擎未產出完整影片。',
  OUTPUT_MISMATCH: '影片規格與分鏡設定不符。',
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

  useEffect(() => {
    const controller = new AbortController()
    listStudioEngines(controller.signal).then((items) => {
      if (controller.signal.aborted) return
      const available = items.map(({ id }) => id).filter(
        (id): id is CodeVideoEngine => id === 'remotion' || id === 'motion_canvas',
      )
      setEngines(available)
      setEngine(available[0] ?? '')
    }).catch(() => {
      if (!controller.signal.aborted) setMessage('無法讀取本機引擎。請確認站內服務可用。')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [])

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

  function createPreview() {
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
      <label>科普主題<input maxLength={100} value={topic} onChange={(event) => {
        invalidate(); setTopic(event.target.value)
      }} /></label>
      <button type="button" onClick={() => {
        invalidate(); setTopic('黑洞是什麼？'); setSegments(EXAMPLE_SEGMENTS.map((s) => ({ ...s })))
      }}>填入範例</button>
      {segments.map((segment, i) => <fieldset key={i}>
        <legend>第 {i + 1} 段</legend>
        <label>標題<input maxLength={100} value={segment.title} onChange={(e) => update(i, { title: e.target.value })} /></label>
        <label>秒數<input type="number" min={1} max={15} value={segment.seconds || ''} onChange={(e) => update(i, { seconds: Number(e.target.value) })} /></label>
        <label>旁白／字幕<textarea rows={3} maxLength={500} value={segment.narration}
          onChange={(e) => update(i, { narration: e.target.value })} /></label>
        {segments.length > 1 && <button type="button" onClick={() => {
          invalidate(); setSegments(segments.filter((_, index) => index !== i))
        }}>移除第 {i + 1} 段</button>}
      </fieldset>)}
      <div className="cv-controls">
        <button type="button" disabled={segments.length >= 8} onClick={() => {
          invalidate(); setSegments([...segments, { ...emptySegment }])
        }}>新增段落</button>
        <button type="button" disabled={!engine} onClick={createPreview}>預覽腳本與分鏡</button>
      </div>
    </fieldset>
    {preview && <section>
      <h2>2. 腳本與分鏡預覽</h2>
      <p>{preview.topic} · {engineNames[preview.payload.engine_id]} · {preview.duration} 秒 · {preview.dimensions.width} × {preview.dimensions.height}</p>
      {preview.payload.engine_id === 'motion_canvas' && <p>Motion Canvas 此流程渲染圖形分鏡，旁白文字保留於預覽卡。</p>}
      <ol>{preview.segments.map((segment, i) => <li key={i}>
        <h3>{segment.title} · {segment.seconds} 秒</h3>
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
    </section>}
  </main>
}
