import { Check, Plus, Square, Volume2, X } from 'lucide-react'
import { TTS_VOICES } from '../printfilm-studio/canvas/ttsVoices'
import type { VoicePreview } from './useVoicePreview'
import type { DialogueLine, RoleSlot } from '../../lib/directorV5'

export type DialogueRow = DialogueLine & { voice: string; note?: string; busy?: boolean; error?: boolean }

type Props = {
  shotId: string
  shotNo: number
  lines: DialogueRow[]
  castCount: number
  defaultVoice: (slot: RoleSlot) => string
  preview: VoicePreview
  onLines: (lines: DialogueRow[]) => void
  onCommit: (index: number) => void
}

/** 獨立台詞區：每鏡最多 3 條，選說話角色與聲線→試聽→確定後自動塞進音訊列對應槽。 */
export default function ShotDialogue({ shotId, shotNo, lines, castCount, defaultVoice, preview, onLines, onCommit }: Props) {
  const roles = ([1, 2, 3] as RoleSlot[]).slice(0, Math.max(1, castCount))
  const patch = (i: number, p: Partial<DialogueRow>) => onLines(lines.map((l, j) => (j === i ? { ...l, ...p, note: undefined, error: false } : l)))
  const free = roles.find((r) => !lines.some((l) => l.roleSlot === r)) ?? roles[0]
  return (
    <div className="dc-dialogue" aria-label={`鏡 ${shotNo} 台詞`}>
      <div className="dc-sec-head"><span>獨立台詞</span>
        {lines.length < 3 && <button type="button" className="dc-chip" data-testid="add-line" onClick={() => onLines([...lines, { roleSlot: free, voice: defaultVoice(free), text: '' }])}><Plus size={13} aria-hidden /> 台詞</button>}
      </div>
      {lines.map((l, i) => {
        const key = `${shotId}:line:${i}`
        return (
          <div className="dc-line" key={i} data-testid="dialogue-line">
            <select aria-label="說話角色" value={l.roleSlot} onChange={(e) => { const r = Number(e.target.value) as RoleSlot; patch(i, { roleSlot: r, voice: defaultVoice(r) }) }}>
              {roles.map((r) => <option key={r} value={r}>角色 {r}</option>)}
            </select>
            <select aria-label="聲線" value={l.voice} onChange={(e) => patch(i, { voice: e.target.value })}>
              {TTS_VOICES.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
            </select>
            <input data-testid="line-text" aria-label="台詞文字" placeholder="輸入台詞" value={l.text} onChange={(e) => patch(i, { text: e.target.value })} />
            <button type="button" className="dc-chip is-icon" aria-label="試聽" aria-pressed={preview.playing === key} onClick={() => void preview.toggle(key, l.text, l.voice)}>
              {preview.playing === key ? <Square size={13} aria-hidden /> : <Volume2 size={14} aria-hidden />}
            </button>
            <button type="button" className="dc-chip is-primary" data-testid="line-commit" disabled={!l.text.trim() || l.busy} onClick={() => onCommit(i)}>
              <Check size={13} aria-hidden /> {l.busy ? '合成中…' : '確定並加入音訊'}
            </button>
            <button type="button" className="dc-tile-x is-inline" aria-label="刪除台詞" onClick={() => onLines(lines.filter((_, j) => j !== i))}><X size={11} aria-hidden /></button>
            {l.note && <small className={l.error ? 'dc-line-note is-error' : 'dc-line-note'} role="status">{l.note}</small>}
          </div>
        )
      })}
    </div>
  )
}
