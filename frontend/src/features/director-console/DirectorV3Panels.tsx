import { useRef, useState } from 'react'
import LocalFile, { type PickDirectorFile } from './LocalFile'
import { episodeRows, type DirectorStatus, type OutputMode } from '../../lib/directorWorkflow'

export function MusicWorkbench({ url, onUrl, pick }: { url: string; onUrl: (url: string) => void; pick: PickDirectorFile }) {
  const [bpm, setBpm] = useState(120)
  const player = useRef<HTMLAudioElement>(null)
  const [marks, setMarks] = useState<Record<string, number>>({})
  return <section className="dc-v3-mode pf-card" data-testid="mv-workbench">
    <h2>音樂主導 · MV 節拍規劃</h2>
    <div className="dc-mv-controls">
      <LocalFile kind="audio" label="上傳歌曲／主音軌" pick={pick} onUrl={onUrl} />
      <label>BPM <input type="number" min={30} max={300} value={bpm || ''} onChange={e => setBpm(Number(e.target.value))} /></label>
      {bpm >= 30 && bpm <= 300 && <span>每拍 {(60 / bpm).toFixed(2)} 秒</span>}
    </div>
    <label>MV 風格 <input placeholder="例如：霓虹夜景、冷色調" /></label>
    {url && <audio ref={player} controls src={url} preload="metadata" />}
    {url.startsWith('blob:') && <p>主音軌僅供本機預覽，上傳成功後才能組裝。</p>}
    <div className="dc-lyric-grid">{['前奏', '主歌', '副歌', '尾奏'].map(section => <fieldset key={section}>
      <legend>{section}</legend>
      <label>起點（秒） <input type="number" min={0} step={0.1} aria-label={`${section}起點`}
        value={marks[section] ?? ''} onChange={e => setMarks({ ...marks, [section]: Math.max(0, Number(e.target.value)) })} /></label>
      <button type="button" disabled={!url || marks[section] === undefined} onClick={() => {
        if (player.current) player.current.currentTime = marks[section]
      }}>跳到此拍</button>
      <textarea rows={2} placeholder="歌詞或節拍提示" aria-label={`${section}歌詞`} />
    </fieldset>)}</div>
  </section>
}

export function EpisodeSidebar({ status, mode, projectId }: { status: DirectorStatus | null; mode: OutputMode; projectId: number | null }) {
  const [expanded, setExpanded] = useState(true)
  const [selected, setSelected] = useState<number | null>(null)
  const key = `pf-code-director-drafts:${projectId}:${mode}`
  const [drafts, setDrafts] = useState<number[]>(() => {
    try {
      const value: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
      return Array.isArray(value) ? value.filter(n => Number.isSafeInteger(n) && n > 0) : []
    } catch { return [] }
  })
  const rows = episodeRows(status, drafts)
  const current = rows.find(row => row.number === selected) ?? rows[0]
  return <aside className="dc-episode pf-card" aria-label="成品集數預覽">
    <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? '收合成品' : '展開成品'}</button>
    {expanded && <>
      <h2>{mode === 'mv' ? 'MV 版本' : '成品集數'}</h2>
      <nav aria-label="成品選擇">{rows.map(row => <button type="button" key={row.number}
        aria-pressed={row.number === current?.number} onClick={() => setSelected(row.number)}>
        {mode === 'mv' ? `版本 ${row.number}` : `第${({1:'一',2:'二',3:'三'} as Record<number,string>)[row.number] ?? row.number}集`}
      </button>)}</nav>
      {current?.url ? <><video controls src={current.url} preload="metadata" aria-label="成品影片" />
        <a href={current.url} download>下載成品</a></> : <p>{current ? '本機草稿，尚無成品。' : '目前沒有成品。'}</p>}
      <button type="button" onClick={() => {
        const next = Math.max(0, ...rows.map(row => row.number)) + 1
        const updated = [...drafts, next]
        setDrafts(updated)
        setSelected(next)
        try { localStorage.setItem(key, JSON.stringify(updated)) } catch { /* session still works */ }
      }}>{mode === 'mv' ? '+ 新建版本' : '+ 新建下一集'}</button>
    </>}
  </aside>
}
