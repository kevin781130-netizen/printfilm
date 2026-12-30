import { useRef, useState } from 'react'
import { FolderOpen } from 'lucide-react'
import LocalFile, { type PickDirectorFile } from './LocalFile'
import { episodeRows, type DirectorStatus, type OutputMode } from '../../lib/directorWorkflow'
import { analyzeMvAudio, exportMaster, openDirectorOutputFolder } from '../../api/directorAbsorb'
import { exportErrorText, mvNote, type ExportMaster } from '../../lib/directorV12'

export function MusicWorkbench({ url, onUrl, pick }: { url: string; onUrl: (url: string) => void; pick: PickDirectorFile }) {
  const [bpm, setBpm] = useState(120)
  const player = useRef<HTMLAudioElement>(null)
  const [marks, setMarks] = useState<Record<string, number>>({})
  // W4184：主音軌已上傳（/static）才能自動偵測節拍，回填 BPM 與四段起點。
  const [beat, setBeat] = useState<{ busy: boolean; text: string; error: boolean } | null>(null)
  const detect = () => {
    setBeat({ busy: true, text: '偵測中…', error: false })
    analyzeMvAudio(url, bpm)
      .then((a) => { setBpm(a.bpm); setMarks((cur) => ({ ...cur, ...a.sections })); setBeat({ busy: false, text: mvNote(a), error: false }) })
      .catch((e) => setBeat({ busy: false, text: `節拍偵測失敗：${(e as Error)?.message || '請稍後再試'}`, error: true }))
  }
  return <section className="dc-v3-mode pf-card" data-testid="mv-workbench">
    <h2>音樂主導 · MV 節拍規劃</h2>
    <div className="dc-mv-controls">
      <LocalFile kind="audio" label="上傳歌曲／主音軌" pick={pick} onUrl={onUrl} />
      <label>BPM <input type="number" min={30} max={300} value={bpm || ''} onChange={e => setBpm(Number(e.target.value))} /></label>
      {bpm >= 30 && bpm <= 300 && <span>每拍 {(60 / bpm).toFixed(2)} 秒</span>}
      {url.startsWith('/static/') && <button type="button" className="dc-chip" data-testid="mv-analyze" disabled={beat?.busy} onClick={detect}>自動偵測節拍</button>}
      {beat && !beat.busy && <small className={beat.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="mv-analyze-note">{beat.text}</small>}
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
  const [exp, setExp] = useState<{ busy: boolean; result?: ExportMaster; error?: string } | null>(null)
  const [folder, setFolder] = useState<'opening' | 'opened' | 'error' | null>(null)
  const openFolder = async () => {
    if (projectId == null || folder === 'opening') return
    setFolder('opening')
    try {
      const result = await openDirectorOutputFolder(projectId)
      setFolder(result.ok === true ? 'opened' : 'error')
    } catch {
      setFolder('error')
    }
  }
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
      {current?.url
        ? <video controls src={current.url} preload="metadata" aria-label="成品影片" />
        : <p>{current ? '本機草稿，尚無成品。' : '目前沒有成品。'}</p>}
      {(current?.url || projectId != null) && <span className="dc-episode-dl">
        {current?.url && <a href={current.url} download>下載成品</a>}
        {current?.url && projectId != null && <button type="button" className="dc-chip" data-testid="export-master" disabled={exp?.busy} onClick={() => {
          setExp({ busy: true })
          exportMaster(projectId).then((r) => setExp({ busy: false, result: r })).catch((e) => setExp({ busy: false, error: exportErrorText(e) }))
        }}>{exp?.busy ? '匯出中…' : '匯出母帶交接包'}</button>}
        {projectId != null && <button type="button" className="dc-chip" data-testid="open-output-folder"
          disabled={folder === 'opening'} onClick={openFolder}>
          <FolderOpen size={15} aria-hidden="true" />{folder === 'opening' ? '開啟中…' : '開啟輸出資料夾'}
        </button>}
      </span>}
      {current?.url && exp?.error && <small className="dc-note is-error" role="status" data-testid="export-note">{exp.error}</small>}
      {current?.url && exp?.result && <span className="dc-export-links" data-testid="export-links"><a href={exp.result.master} download>母帶 MP4</a><a href={exp.result.handoff} download>cutpilot_handoff.json</a>{exp.result.endFrame && <a href={exp.result.endFrame} download>下集首幀 PNG</a>}</span>}
      {folder && folder !== 'opening' && <small className={folder === 'error' ? 'dc-note is-error' : 'dc-note'}
        role="status" data-testid="folder-note">{folder === 'opened' ? '已開啟輸出資料夾' : '無法開啟輸出資料夾，請稍後再試。'}</small>}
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
