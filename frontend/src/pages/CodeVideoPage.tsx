import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CODE_VIDEO_URL } from '../lib/siteLinks'
import './codeVideo.css'

const example = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">
  <rect width="1280" height="720" fill="#111627"/>
  <circle cx="640" cy="360" r="236" fill="none" stroke="#445075" stroke-width="2"/>
  <circle cx="640" cy="360" r="95" fill="#ffbd67"/>
  <circle cx="876" cy="360" r="28" fill="#70e2d1">
    <animateTransform attributeName="transform" type="rotate"
      from="0 640 360" to="360 640 360" dur="5s" repeatCount="indefinite"/>
  </circle>
</svg>`

export default function CodeVideoPage() {
  const [code, setCode] = useState(example)
  const [duration, setDuration] = useState(5)
  const [width, setWidth] = useState(1280)
  const [video, setVideo] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const canvas = useRef<HTMLCanvasElement>(null)
  const job = useRef<AbortController | null>(null)
  useEffect(() => () => job.current?.abort(), [])
  useEffect(() => () => { if (video) URL.revokeObjectURL(video) }, [video])

  async function render() {
    const surface = canvas.current
    if (!surface || job.current) return
    const controller = new AbortController()
    job.current = controller
    setBusy(true)
    setError('')
    setVideo('')
    let stream: MediaStream | undefined
    let frame = 0
    // SVG is decoded in image mode only. Never mount user markup in the document.
    let source = ''
    try {
      if (!window.MediaRecorder || !surface.captureStream || !MediaRecorder.isTypeSupported('video/webm')) {
        throw new Error('当前浏览器不支持 WebM 录制，请用桌面版 Chrome 或 Edge。')
      }
      // Canvas snapshots SVG at time zero. Shift SMIL timelines to the frame time.
      if (/<!DOCTYPE/i.test(code)) throw new Error('请移除 SVG 的 DOCTYPE 声明。')
      const doc = new DOMParser().parseFromString(code, 'image/svg+xml')
      const svg = doc.documentElement
      if (svg.localName !== 'svg' || svg.namespaceURI !== 'http://www.w3.org/2000/svg' || doc.querySelector('parsererror')) {
        throw new Error('无法读取 SVG，请检查根元素、命名空间与标签。')
      }
      svg.setAttribute('width', String(width))
      svg.setAttribute('height', String(width * 9 / 16))
      const animations = Array.from(svg.querySelectorAll('animate, animateTransform, animateMotion, set'), node => {
        const time = (node.getAttribute('begin') || '0').trim()
        if (!/^-?\d+(?:\.\d+)?(?:ms|s)?$/.test(time)) throw new Error('动画 begin 请使用秒或毫秒。')
        const offset = parseFloat(time) * (time.endsWith('ms') ? 1 : 1000)
        return { node, offset }
      })
      const serializer = new XMLSerializer()
      const image = new Image()
      async function snapshot(ms: number) {
        for (const { node, offset } of animations) node.setAttribute('begin', String(offset - ms) + 'ms')
        URL.revokeObjectURL(source)
        source = URL.createObjectURL(new Blob([serializer.serializeToString(svg)], { type: 'image/svg+xml' }))
        image.src = source
        await image.decode()
      }
      await snapshot(0)
      if (controller.signal.aborted) return
      const ctx = surface.getContext('2d', { alpha: false })
      if (!ctx) throw new Error('无法创建画布')
      stream = surface.captureStream(30)
      const recorder = new MediaRecorder(stream, { mimeType: 'video/webm' })
      const chunks: Blob[] = []
      await new Promise<void>((resolve, reject) => {
        recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data) }
        recorder.onstop = () => resolve()
        recorder.onerror = () => reject(new Error('录制失败，请降低分辨率后重试。'))
        controller.signal.onabort = () => { if (recorder.state !== 'inactive') recorder.stop() }
        recorder.start()
        const start = performance.now()
        async function draw() {
          const elapsed = Math.round(performance.now() - start)
          if (elapsed && animations.length) await snapshot(elapsed)
          if (recorder.state === 'inactive') return
          ctx!.fillStyle = '#111627'
          ctx!.fillRect(0, 0, width, width * 9 / 16)
          ctx!.drawImage(image, 0, 0, width, width * 9 / 16)
          if (performance.now() - start >= duration * 1000) recorder.stop()
          else frame = requestAnimationFrame(() => void draw().catch(reject))
        }
        void draw().catch(reject)
      })
      if (controller.signal.aborted) return
      if (!chunks.length) throw new Error('录制结果为空，请重试。')
      setVideo(URL.createObjectURL(new Blob(chunks, { type: 'video/webm' })))
    } catch (err) {
      setError(err instanceof Error ? err.message : '生成失败')
    } finally {
      cancelAnimationFrame(frame)
      stream?.getTracks().forEach(track => track.stop())
      URL.revokeObjectURL(source)
      job.current = null
      setBusy(false)
    }
  }

  return <main className="pf-code-video">
    <Link to="/">← PRINTFILM</Link>
    <h1>代码生视频</h1>
    <p>在当前浏览器录制 SVG 动画，代码不会上传。支持自包含 SVG 与 SMIL 动画，不执行脚本。录制时请保持页面可见。</p>
    <div className="cv-grid">
      <section>
        <label htmlFor="cv-code">SVG 动画代码</label>
        <textarea id="cv-code" spellCheck={false} maxLength={200000} disabled={busy} value={code} onChange={e => setCode(e.target.value)} />
        <div className="cv-controls">
          <label>时长 <select disabled={busy} value={duration} onChange={e => setDuration(Number(e.target.value))}>
            {[3, 5, 10, 15, 30].map(s => <option key={s} value={s}>{s} 秒</option>)}
          </select></label>
          <label>画质 <select disabled={busy} value={width} onChange={e => setWidth(Number(e.target.value))}>
            <option value="1280">720p</option><option value="1920">1080p</option>
          </select></label>
          <button disabled={!code.trim()} onClick={() => busy ? job.current?.abort() : void render()}>{busy ? '取消录制' : '生成视频'}</button>
        </div>
        {error && <p role="alert">{error}</p>}
      </section>
      <section>
        <strong>{busy ? '正在录制' : '视频预览'}</strong>
        <canvas ref={canvas} hidden={!!video} width={width} height={width * 9 / 16} />
        {video && <><video controls src={video} /><a download="printfilm.webm" href={video}>下载 WebM</a></>}
      </section>
    </div>
    <p><a href={CODE_VIDEO_URL} rel="noopener noreferrer" target="_blank">AI 讲解动画与旁白 ↗</a> · 外部服务需单独登录</p>
  </main>
}
