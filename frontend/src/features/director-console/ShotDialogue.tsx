import { Check, Lock, Plus, X } from 'lucide-react'
import type { DialogueLine, RoleSlot } from '../../lib/directorV5'
import { EMOTIONS, asEmotion } from '../../lib/directorV7'

export type DialogueRow = DialogueLine & { voice: string; note?: string; busy?: boolean; error?: boolean }

type Props = {
  shotNo: number
  lines: DialogueRow[]
  castCount: number
  /** 該角色在頂部角色卡鎖定的聲線（台詞確定時取用）；只用來決定顯示哪一行小字。 */
  defaultVoice: (slot: RoleSlot) => string
  voiceInfo?: (slot: RoleSlot) => { label: string; locked: boolean }
  onLines: (lines: DialogueRow[]) => void
  onCommit: (index: number) => void
}

/** 獨立台詞區：每鏡最多 3 條，只選說話角色＋寫台詞＋確定；聲線一律沿用頂部角色卡鎖定的聲線（在那裡選、試聽）。 */
export default function ShotDialogue({ shotNo, lines, castCount, defaultVoice, voiceInfo, onLines, onCommit }: Props) {
  const roles = ([1, 2, 3] as RoleSlot[]).slice(0, Math.max(1, castCount))
  const patch = (i: number, p: Partial<DialogueRow>) => onLines(lines.map((l, j) => (j === i ? { ...l, ...p, note: undefined, error: false } : l)))
  const free = roles.find((r) => !lines.some((l) => l.roleSlot === r)) ?? roles[0]
  return (
    <div className="dc-dialogue" aria-label={`鏡 ${shotNo} 台詞`}>
      <div className="dc-sec-head"><span>獨立台詞</span>
        {lines.length < 3 && <button type="button" className="dc-chip" data-testid="add-line" onClick={() => onLines([...lines, { roleSlot: free, voice: defaultVoice(free), text: '', emotion: '平靜' }])}><Plus size={13} aria-hidden /> 台詞</button>}
      </div>
      {lines.map((l, i) => {
        return (
          <div className="dc-line" key={i} data-testid="dialogue-line">
            <select aria-label="說話角色" value={l.roleSlot} onChange={(e) => { const r = Number(e.target.value) as RoleSlot; patch(i, { roleSlot: r, voice: defaultVoice(r) }) }}>
              {roles.map((r) => <option key={r} value={r}>角色 {r}</option>)}
            </select>
            <select data-testid="line-emotion" aria-label="情緒" value={asEmotion(l.emotion)} onChange={(e) => patch(i, { emotion: e.target.value })}>
              {EMOTIONS.map((e) => <option key={e.label} value={e.label}>{e.label}</option>)}
            </select>
            <input data-testid="line-text" aria-label="台詞文字" placeholder="輸入台詞" value={l.text} onChange={(e) => patch(i, { text: e.target.value })} />
            <button type="button" className="dc-chip is-primary" data-testid="line-commit" disabled={!l.text.trim() || l.busy} onClick={() => onCommit(i)}>
              <Check size={13} aria-hidden /> {l.busy ? '合成中…' : '確定並加入音訊'}
            </button>
            <button type="button" className="dc-tile-x is-inline" aria-label="刪除台詞" onClick={() => onLines(lines.filter((_, j) => j !== i))}><X size={11} aria-hidden /></button>
            {voiceInfo && (() => { const v = voiceInfo(l.roleSlot); return <small className={v.locked ? 'dc-line-voice is-locked' : 'dc-line-voice'} data-testid="line-voice">{v.locked ? <Lock size={11} aria-hidden /> : null}沿用角色 {l.roleSlot} {v.locked ? '已鎖定' : '聲線'}：{v.label}</small> })()}
            {l.note && <small className={l.error ? 'dc-line-note is-error' : 'dc-line-note'} role="status">{l.note}</small>}
          </div>
        )
      })}
    </div>
  )
}
