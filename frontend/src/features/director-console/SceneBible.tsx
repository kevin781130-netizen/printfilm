import { useState } from 'react'
import { Plus, Sparkles, X } from 'lucide-react'
import { generateDirectorScene } from '../../api/directorWorkflow'
import { LIGHTINGS, SCENE_ANGLES, applyGeneratedScene, buildSceneGenBody, type SceneAngle, type SceneSlot } from '../../lib/directorV10'
import { useGpuConfirm } from './GpuConfirm'
import LocalFile, { type PickDirectorFile } from './LocalFile'

type Props = { projectId: number | null; pick: PickDirectorFile; scenes: SceneSlot[]; onScenes: (next: SceneSlot[]) => void }

/** W4176：場景 1–3 定稿（Scene Bible）：上方「生成定稿場景空景」（預設收合）＋下方 3 張場景卡（主景＋光影＋選配反打角）。 */
export default function SceneBible({ projectId, pick, scenes, onScenes }: Props) {
  const [slot, setSlot] = useState(1)
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [lighting, setLighting] = useState<string>(LIGHTINGS[0])
  const [angle, setAngle] = useState<SceneAngle>('main')
  const [refUrl, setRefUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null)
  const [askGpu, gpuNode] = useGpuConfirm()
  const run = () => {
    if (projectId == null || !desc.trim() || !name.trim() || busy) return
    void askGpu(`生成場景 ${slot} 無人空景（${angle === 'main' ? '主景' : '反打角'}）。`).then((ok) => { if (ok) start() })
  }
  const start = () => {
    if (projectId == null) return
    setBusy(true)
    setNote(null)
    generateDirectorScene(projectId, buildSceneGenBody({ slot, name, desc, lighting, angle, refUrl }))
      .then((raw) => {
        const next = applyGeneratedScene(scenes, raw)
        if (!next) throw new Error('shape')
        onScenes(next)
        setNote({ text: `已填入場景 ${slot} 的${angle === 'main' ? '主景' : '反打角'}，分鏡卡可直接選用。`, error: false })
      })
      .catch(() => setNote({ text: '生成失敗：請確認後端生成服務與 GPU 可用後再試。', error: true }))
      .finally(() => setBusy(false))
  }
  const setField = (i: number, patch: Partial<SceneSlot>) => onScenes(scenes.map((s, j) => (j === i ? { ...s, ...patch } : s)))
  const i2i = !!refUrl
  return (
    <div className="dc-scenes" data-testid="scene-bible">
      <details className="dc-chargen" data-testid="scenegen">
        <summary><Sparkles size={14} aria-hidden /> 生成定稿場景空景</summary>
        <div className="dc-chargen-body">
          <div className="dc-scenegen-row">
            <select data-testid="scenegen-slot" aria-label="目標場景" value={slot} onChange={(e) => setSlot(Number(e.target.value))}>
              {[1, 2, 3].map((n) => <option key={n} value={n}>場景 {n}</option>)}
            </select>
            <input data-testid="scenegen-name" aria-label="場景名稱" placeholder="場景名稱" value={name} maxLength={64} onChange={(e) => setName(e.target.value)} />
          </div>
          <textarea data-testid="scenegen-desc" aria-label="場景描述" rows={2} placeholder="場景描述：空間、陳設、時代感（不要寫人物）" value={desc} maxLength={1000} onChange={(e) => setDesc(e.target.value)} />
          <div className="dc-scenegen-row is-even">
            <select data-testid="scenegen-lighting" aria-label="光影" value={lighting} onChange={(e) => setLighting(e.target.value)}>
              {LIGHTINGS.map((l) => <option key={l} value={l}>{l}</option>)}
            </select>
            <select data-testid="scenegen-angle" aria-label="角度" value={angle} onChange={(e) => setAngle(e.target.value as SceneAngle)}>
              {SCENE_ANGLES.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
            </select>
          </div>
          <div className="dc-chargen-ref">
            {refUrl ? (
              <span className="dc-chargen-thumb">
                <img src={refUrl} alt="參考場景圖" />
                <button type="button" aria-label="清除參考場景圖" onClick={() => setRefUrl('')}><X size={12} aria-hidden /></button>
              </span>
            ) : (
              <LocalFile kind="image" label="選擇參考場景圖（選填）" pick={pick} onUrl={(url) => setRefUrl(url)} className="dc-chargen-add" testId="scenegen-ref-add">+</LocalFile>
            )}
            <span className="dc-chargen-reftext">
              <strong>參考場景圖（選填）</strong>
              <span className={`dc-mode-badge is-${i2i ? 'i2i' : 't2i'}`} data-testid="scenegen-mode">{i2i ? '圖生圖（風格參考）' : '文生圖'}</span>
            </span>
          </div>
          <button type="button" className="dc-chip is-primary" data-testid="scenegen-go" disabled={busy || !desc.trim() || !name.trim() || projectId == null} onClick={run}>
            {busy ? '生成中…' : '生成無人空景（使用 GPU）'}
          </button>
          {note && <small className={note.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="scenegen-note">{note.text}</small>}
        </div>
      </details>
      <div className="dc-scene-row">
        {scenes.map((s, i) => (
          <div key={s.slot} className="dc-scene-card" data-testid="scene-card">
            <strong className="dc-scene-title">場景 {s.slot}{s.name ? `・${s.name}` : ''}</strong>
            <div className="dc-scene-thumbs">
              <div className="dc-cast-slot">
                <LocalFile kind="image" label={`選本機圖片：場景 ${s.slot} 主景`} pick={pick} onUrl={(url) => setField(i, { main: url })}>
                  {s.main ? <img src={s.main} alt={`場景 ${s.slot} 主景`} /> : <Plus size={20} aria-hidden />}
                </LocalFile>
                {s.main && <button type="button" className="dc-tile-x" aria-label={`清除場景 ${s.slot} 主景`} onClick={() => setField(i, { main: '' })}><X size={11} aria-hidden /></button>}
              </div>
              {s.reverse ? (
                <div className="dc-cast-slot is-small">
                  <img src={s.reverse} alt={`場景 ${s.slot} 反打角`} />
                  <button type="button" className="dc-tile-x" aria-label={`清除場景 ${s.slot} 反打角`} onClick={() => setField(i, { reverse: '' })}><X size={11} aria-hidden /></button>
                </div>
              ) : (
                <LocalFile kind="image" label={`選本機圖片：場景 ${s.slot} 反打角`} pick={pick} onUrl={(url) => setField(i, { reverse: url })} className="dc-scene-rev-add" testId="scene-add-reverse">+ 反打角</LocalFile>
              )}
            </div>
            <span className="dc-scene-light">{s.lighting}</span>
          </div>
        ))}
      </div>
      {gpuNode}
    </div>
  )
}
