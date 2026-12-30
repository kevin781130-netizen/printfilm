import type { PickDirectorFile } from './LocalFile'
import { OUTPUT_MODES, type OutputMode } from '../../lib/directorWorkflow'
import { CheckCircle2, Dices, Lock, Plus, RotateCcw, Trash2, Wand2 } from 'lucide-react'
import ShotDialogue, { type DialogueRow } from './ShotDialogue'
import type { RoleSlot } from '../../lib/directorV5'
import type { VoicePreview } from './useVoicePreview'
import type { DirectorShot } from '../../lib/directorConsole'
import {
  CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES, asCameraAngle, asCameraMovement, asShotSize, type BeatTable,
} from '../../lib/shotGrammar'
import type { ShotMediaMap, MediaItem } from '../../lib/shotMedia'
import ShotMediaStrip from './ShotMediaStrip'

type GrammarPatch = Partial<Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'beatId'>>

type Props = {
  pick: PickDirectorFile
  mode: OutputMode
  shots: DirectorShot[]
  media: ShotMediaMap
  beats: BeatTable
  onGrammar: (id: string, patch: GrammarPatch) => void
  onDuration: (id: string, sec: number) => void
  onNarration: (id: string, text: string) => void
  onToggle: (id: string) => void
  onRemove: (id: string) => void
  onAdd: () => void
  onMedia: (id: string, items: MediaItem[]) => void
  preview: VoicePreview
  castCount: number
  defaultVoice: (slot: RoleSlot) => string
  dialogues: Readonly<Record<string, DialogueRow[]>>
  onDialogues: (id: string, lines: DialogueRow[]) => void
  onCommitLine: (id: string, index: number) => void
  h3Prompts: Readonly<Record<string, string>>
  onFormat: (id: string) => void
  onFormatAll: () => void
  inherit: Readonly<Record<string, boolean>>
  /** W4157：鏡頭 id → 鎖定的 seed；沒有＝隨機。 */
  seeds: Readonly<Record<string, number>>
  onSeedToggle: (id: string) => void
  onSeed: (id: string, seed: number) => void
  /** MV 頁：不顯示對話台詞區。 */
  musicVideo?: boolean
  onInherit: (id: string) => void
  confirmed: Readonly<Record<string, boolean>>
  onConfirm: (id: string) => void
  onRegen: (id: string) => void
  regenId: string | null
  regenNote: { id: string; text: string; error: boolean } | null
}

const isAuto = (shot: DirectorShot, field: string) => !shot.manualFields?.includes(field)

/** 中央「分鏡主舞台」：兩欄寬敞分鏡卡網格；尾端 + 新增鏡頭，鏡數不設上限。 */
export default function ShotStage({ shots, media, beats, onGrammar, onDuration, onNarration, onToggle, onRemove, onAdd, onMedia, pick, mode, preview, castCount, defaultVoice, dialogues, onDialogues, onCommitLine, h3Prompts, onFormat, onFormatAll, inherit, onInherit, seeds, onSeedToggle, onSeed, musicVideo, confirmed, onConfirm, onRegen, regenId, regenNote }: Props) {
  const { minSec, maxSec } = OUTPUT_MODES[mode]
  const beatReady = beats.status === 'ready'
  return (
    <section className="dc-board" aria-label="分鏡主舞台" data-testid="shot-stage">
      <div className="dc-board-head">
        <h2>分鏡主舞台</h2>
        <p>畫面腳本、獨立台詞、素材三排分開；虛線＝自動預填。</p>
        <button type="button" className="dc-chip" data-testid="h3-format-all" onClick={onFormatAll}><Wand2 size={14} aria-hidden /> 全部鏡頭依 H3 格式運算</button>
      </div>
      <ol className="dc-shot-grid">
        {shots.map((shot) => (
          <li key={shot.id} className={shot.selected ? 'dc-shot-card' : 'dc-shot-card is-off'} data-testid="shot-card" data-shot-id={shot.id}>
            <div className="dc-card-head">
              <label className="dc-card-no">
                <input type="checkbox" checked={shot.selected} onChange={() => onToggle(shot.id)} aria-label={`鏡頭 ${shot.shot_no} 進入成片`} />
                <strong>#{String(shot.shot_no).padStart(2, '0')}</strong>
              </label>
              <label className="dc-card-sec">
                <input type="number" min={minSec} max={maxSec} step={0.5} value={shot.durationSec} aria-label={`鏡 ${shot.shot_no} 秒數`} onChange={(e) => onDuration(shot.id, Math.min(maxSec, Math.max(minSec, Number(e.target.value) || 5)))} />
                <span>秒</span>
              </label>
              <button type="button" className="dc-icon-btn" aria-label={`刪除鏡頭 ${shot.shot_no}`} data-testid="remove-shot" onClick={() => onRemove(shot.id)}>
                <Trash2 size={16} aria-hidden />
              </button>
            </div>
            {shot.videoUrl && <video className="dc-shot-video" src={shot.videoUrl} controls preload="metadata" aria-label={`鏡 ${shot.shot_no} 成果預覽`} />}
            <div className="dc-sec-head"><span>畫面腳本</span>
              {shot.shot_no > 1 && <label className="dc-inherit"><input type="checkbox" data-testid="inherit-prev" checked={!!inherit[shot.id]} onChange={() => onInherit(shot.id)} /> 繼承上鏡尾幀</label>}
              <button type="button" className="dc-chip" data-testid="h3-format" onClick={() => onFormat(shot.id)}><Wand2 size={13} aria-hidden /> 依 H3 格式運算</button>
            </div>
            <textarea className="dc-card-text" rows={2} value={shot.narration} aria-label={`鏡 ${shot.shot_no} 畫面腳本`} onChange={(e) => onNarration(shot.id, e.target.value)} />
            {h3Prompts[shot.id] && <details className="dc-h3-prompt" data-testid="h3-prompt"><summary>H3 導演提示詞</summary><pre>{h3Prompts[shot.id]}</pre></details>}
            {!musicVideo && <ShotDialogue shotId={shot.id} shotNo={shot.shot_no} lines={dialogues[shot.id] ?? []} castCount={castCount} defaultVoice={defaultVoice} preview={preview}
              onLines={(lines) => onDialogues(shot.id, lines)} onCommit={(i) => onCommitLine(shot.id, i)} />}
            <ShotMediaStrip pick={pick} shotNo={shot.shot_no} items={media[shot.id] ?? []} onChange={(items) => onMedia(shot.id, items)} />
            <div className="dc-caps" aria-label={`鏡頭 ${shot.shot_no} 鏡位參數`}>
              <label className={isAuto(shot, 'shotSize') ? 'dc-cap is-prefill' : 'dc-cap'}>
                <span>鏡頭大小</span>
                <select value={shot.shotSize ?? ''} onChange={(e) => onGrammar(shot.id, { shotSize: asShotSize(e.target.value) })}>
                  <option value="">未標註</option>
                  {Object.entries(SHOT_SIZES).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select>
              </label>
              <label className={isAuto(shot, 'cameraAngle') ? 'dc-cap is-prefill' : 'dc-cap'}>
                <span>機位角度</span>
                <select value={shot.cameraAngle ?? ''} onChange={(e) => onGrammar(shot.id, { cameraAngle: asCameraAngle(e.target.value) })}>
                  <option value="">未標註</option>
                  {Object.entries(CAMERA_ANGLES).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select>
              </label>
              <label className={isAuto(shot, 'cameraMovement') ? 'dc-cap is-prefill' : 'dc-cap'}>
                <span>運鏡</span>
                <select value={shot.cameraMovement ?? ''} onChange={(e) => onGrammar(shot.id, { cameraMovement: asCameraMovement(e.target.value) })}>
                  <option value="">未標註</option>
                  {Object.entries(CAMERA_MOVEMENTS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select>
              </label>
              <label className={isAuto(shot, 'beatId') ? 'dc-cap is-prefill' : 'dc-cap'}>
                <span>所屬節拍</span>
                <select value={beatReady && shot.beatId ? shot.beatId : ''} disabled={!beatReady} title={beatReady ? undefined : '尚未建立節拍表'} onChange={(e) => onGrammar(shot.id, { beatId: e.target.value || undefined })}>
                  <option value="">{beatReady ? '未綁定' : '尚無節拍表'}</option>
                  {beatReady && beats.beats.map((b) => <option key={b.beat_id} value={b.beat_id}>{b.sequence}. {b.summary}</option>)}
                </select>
              </label>
            </div>
            <div className="dc-card-foot">
              <button type="button" className="dc-chip" data-testid="regen-shot" disabled={regenId !== null} onClick={() => onRegen(shot.id)}>
                <RotateCcw size={14} aria-hidden /> {regenId === shot.id ? '重生成中…' : '重生成此鏡'}
              </button>
              <span className={seeds[shot.id] !== undefined ? 'dc-seed is-locked' : 'dc-seed'}>
                <button type="button" className="dc-chip" data-testid="seed-toggle" aria-pressed={seeds[shot.id] !== undefined} title={seeds[shot.id] !== undefined ? '點一下解鎖回隨機' : '點一下鎖定 Seed'} onClick={() => onSeedToggle(shot.id)}>
                  {seeds[shot.id] !== undefined ? <><Lock size={13} aria-hidden /> Seed</> : <><Dices size={14} aria-hidden /> 隨機 Seed</>}
                </button>
                {seeds[shot.id] !== undefined && <input type="number" min={0} max={2147483647} step={1} data-testid="seed-value" aria-label={`鏡 ${shot.shot_no} Seed`} value={seeds[shot.id]}
                  onChange={(e) => { const n = Math.round(Number(e.target.value)); if (Number.isSafeInteger(n) && n >= 0) onSeed(shot.id, Math.min(2147483647, n)) }} />}
              </span>
              <button type="button" className={confirmed[shot.id] ? 'dc-chip is-ok' : 'dc-chip'} data-testid="confirm-shot" aria-pressed={!!confirmed[shot.id]} onClick={() => onConfirm(shot.id)}>
                {confirmed[shot.id] ? '取消確認' : '確認此鏡'}
              </button>
              {confirmed[shot.id] && <span className="dc-ok-badge" data-testid="confirmed-badge"><CheckCircle2 size={14} aria-hidden /> 已確認</span>}
              {regenNote?.id === shot.id && <small className={regenNote.error ? 'dc-note is-error' : 'dc-note'} role="status">{regenNote.text}</small>}
            </div>
          </li>
        ))}
        <li className="dc-shot-add">
          <button type="button" className="dc-add-shot" onClick={onAdd} data-testid="add-shot">
            <Plus size={22} aria-hidden />
            <strong>+ 新增鏡頭</strong>
            <span>不限鏡數；新鏡頭自動沿用上一鏡秒數並預填鏡位</span>
          </button>
        </li>
      </ol>
    </section>
  )
}
