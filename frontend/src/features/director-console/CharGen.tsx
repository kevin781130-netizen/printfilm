import { useState } from 'react'
import { Sparkles, X } from 'lucide-react'
import { generateDirectorCharacter } from '../../api/directorWorkflow'
import { buildCharGenBody, charGenMode, parseGeneratedCharacter, type GeneratedCharacter } from '../../lib/directorV9'
import { useGpuConfirm } from './GpuConfirm'
import LocalFile, { type PickDirectorFile } from './LocalFile'

/** W4170：角色鎖臉前的「生成角色三視圖」：選槽＋名稱＋外觀描述 → GPU 確認 → 回填該角色頭肩與三視圖。預設收合。 */
export default function CharGen({ projectId, onDone, pick }: { projectId: number | null; onDone: (g: GeneratedCharacter) => void; pick: PickDirectorFile }) {
  const [slot, setSlot] = useState(1)
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [refUrl, setRefUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null)
  const [askGpu, gpuNode] = useGpuConfirm()
  const run = () => {
    if (projectId == null || !desc.trim() || busy) return
    void askGpu(`生成角色 ${slot} 三視圖（2304×1536＋1024×1024）。`).then((ok) => { if (ok) start() })
  }
  const start = () => {
    if (projectId == null) return
    setBusy(true)
    setNote(null)
    generateDirectorCharacter(projectId, buildCharGenBody({ slot, name, desc, refUrl }))
      .then((raw) => {
        const g = parseGeneratedCharacter(raw)
        if (!g) throw new Error('shape')
        onDone(g)
        setNote({ text: `已填入角色 ${g.roleSlot} 的頭肩與三視圖，可直接一鍵貼合全鏡。`, error: false })
      })
      .catch(() => setNote({ text: '生成失敗：請確認後端生成服務與 GPU 可用後再試。', error: true }))
      .finally(() => setBusy(false))
  }
  return (
    <details className="dc-chargen" data-testid="chargen">
      <summary><Sparkles size={14} aria-hidden /> 生成角色三視圖</summary>
      <div className="dc-chargen-body">
      <div className="dc-chargen-row">
        <select data-testid="chargen-slot" aria-label="目標角色" value={slot} onChange={(e) => setSlot(Number(e.target.value))}>
          {[1, 2, 3].map((n) => <option key={n} value={n}>角色 {n}</option>)}
        </select>
        <input data-testid="chargen-name" aria-label="角色名稱" placeholder="角色名稱（選填）" value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
      </div>
      <textarea data-testid="chargen-desc" aria-label="外觀描述" rows={2} placeholder="外觀描述：髮型、服裝、年齡特徵…" value={desc} maxLength={600} onChange={(e) => setDesc(e.target.value)} />
      <div className="dc-chargen-ref">
        {refUrl ? (
          <span className="dc-chargen-thumb" data-testid="chargen-ref-thumb">
            <img src={refUrl} alt="參考人物圖" />
            <button type="button" aria-label="清除參考人物圖" data-testid="chargen-ref-clear" onClick={() => setRefUrl('')}><X size={12} aria-hidden /></button>
          </span>
        ) : (
          <LocalFile kind="image" label="選擇參考人物圖（選填）" pick={pick} onUrl={(url) => setRefUrl(url)} className="dc-chargen-add" testId="chargen-ref-add">+</LocalFile>
        )}
        <span className="dc-chargen-reftext">
          <strong>參考人物圖（選填）</strong>
          <span className={`dc-mode-badge is-${charGenMode(refUrl).mode}`} data-testid="chargen-mode">{charGenMode(refUrl).label}</span>
        </span>
      </div>
      <small className="dc-chargen-spec">固定生成 2304×1536 全身三視圖＋1024×1024 頭肩鎖臉（6 steps）</small>
      <button type="button" className="dc-chip is-primary" data-testid="chargen-go" disabled={busy || !desc.trim() || projectId == null} onClick={run}>
        {busy ? '生成中…' : '生成角色三視圖（使用 GPU）'}
      </button>
      {note && <small className={note.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="chargen-note">{note.text}</small>}
      </div>
      {gpuNode}
    </details>
  )
}
