import { buildStoryboardMarkdown } from '../../lib/storyboardMarkdown'
import type { PickDirectorFile } from './LocalFile'
import type { BlockingClip } from '../../lib/directorV12'
import type { SceneSlot, ShotScene } from '../../lib/directorV10'
import { OUTPUT_MODES, type OutputMode } from '../../lib/directorWorkflow'
import { CheckCircle2, Dices, Lock, Mic, Plus, RotateCcw, Trash2 } from 'lucide-react'
import ShotDialogue, { type DialogueRow } from './ShotDialogue'
import type { RoleSlot } from '../../lib/directorV5'
import type { DirectorShot } from '../../lib/directorConsole'
import {
  CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES, asCameraAngle, asCameraMovement, asShotSize, type BeatTable,
} from '../../lib/shotGrammar'
import type { ShotMediaMap, MediaItem } from '../../lib/shotMedia'
import type { MediaLibraryItem } from '../../api/drama'
import ShotMediaStrip from './ShotMediaStrip'
import ShotLora from './ShotLora'
import type { LoraPick } from '../../lib/directorV6'
import type { ShotLoraOverrides } from '../../lib/directorShotLora'
import { FOLLOW_BLOCKOUT, FOLLOW_BLOCKOUT_LABEL, FOLLOW_HINT, blockoutFollowedFields, cameraSelectValue, type CameraField } from '../../lib/directorV9'

type GrammarPatch = Partial<Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'beatId'>>

type Props = {
  /** W4184：影片列「帶入白模」讀取本專案白模產物。 */
  fetchBlocking?: (shotNo: number) => Promise<BlockingClip[]>
  /** W4176：每鏡綁定場景（0＝無場景）與可用場景（有主景才可選）。 */
  sceneOf?: (id: string) => ShotScene
  scenes?: readonly SceneSlot[]
  onScene?: (id: string, pick: ShotScene) => void
  pick: PickDirectorFile
  mode: OutputMode
  shots: DirectorShot[]
  media: ShotMediaMap
  beats: BeatTable
  onGrammar: (id: string, patch: GrammarPatch) => void
  /** W4173：影片 1（白模）存在時，下拉選「跟隨白模」或改選實際值。 */
  onCamera?: (id: string, field: CameraField, value: string) => void
  onDuration: (id: string, sec: number) => void
  onNarration: (id: string, text: string) => void
  onToggle: (id: string) => void
  onRemove: (id: string) => void
  onAdd: () => void
  onMedia: (id: string, items: MediaItem[]) => void
  castCount: number
  defaultVoice: (slot: RoleSlot) => string
  voiceInfo?: (slot: RoleSlot) => { label: string; locked: boolean }
  dialogues: Readonly<Record<string, DialogueRow[]>>
  onDialogues: (id: string, lines: DialogueRow[]) => void
  onCommitLine: (id: string, index: number) => void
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
  /** W4166：實際送進 /plan、/render 的生效提示詞（即時計算）與目前 SKILL 名稱。 */
  promptFor?: (shot: DirectorShot) => string
  skillName?: string
  /** W4195：選配對嘴精修——僅該鏡已有影片＋音訊時顯示；預設不自動跑，走頁內 GpuConfirm。 */
  onLipsync?: (id: string) => void
  /** W4219 漫劇 P4：既有素材目錄載入函式（僅在有傳入時顯示按鈕；點擊才打）。 */
  fetchLibraryAssets?: () => Promise<MediaLibraryItem[]>
  /** W4237 MV V2：鏡卡二元切換（🎤 歌手對唱／🎬 視覺空鏡）與「切入此段原曲對嘴」。 */
  onMvShotType?: (id: string, shotType: 'singing' | 'broll') => void
  onSliceVocal?: (id: string) => void
  /** W4237 MV V2：切片結果回饋（單鏡）。 */
  mvSliceNote?: { id: string; text: string; error: boolean } | null
  /** W4301 每鏡 LoRA：可用影片 LoRA 清單、全域設定、每鏡覆蓋與變更回呼（next=null 恢復跟隨全域）；缺任一個就不顯示控制。 */
  loraNames?: readonly string[]
  globalLoras?: readonly LoraPick[]
  loraOverrides?: ShotLoraOverrides
  onLoraOverride?: (id: string, next: LoraPick[] | null) => void
}

const MV_SECTION_LABELS: Record<string, string> = { intro: '前奏', verse: '主歌', chorus: '副歌', outro: '尾奏' }
const MV_ENERGY_LABELS: Record<string, string> = { low: '低能量', medium: '中能量', high: '高能' }

/** 秒數 → `mm:ss.d` 時間碼（如 4 → 00:04.0）。 */
const mvTimecode = (sec: number) => {
  const value = Math.max(0, Number.isFinite(sec) ? sec : 0)
  const m = Math.floor(value / 60)
  const s = value - m * 60
  return `${String(m).padStart(2, '0')}:${s.toFixed(1).padStart(4, '0')}`
}

const isAuto = (shot: DirectorShot, field: string) => !shot.manualFields?.includes(field)

/** 中央「分鏡主舞台」：兩欄寬敞分鏡卡網格；尾端 + 新增鏡頭，鏡數不設上限。 */
export default function ShotStage({ fetchBlocking, sceneOf, scenes, onScene, shots, media, onGrammar, onCamera, onDuration, onNarration, onToggle, onRemove, onAdd, onMedia, pick, mode, castCount, defaultVoice, voiceInfo, dialogues, onDialogues, onCommitLine, inherit, onInherit, seeds, onSeedToggle, onSeed, musicVideo, confirmed, onConfirm, onRegen, regenId, regenNote, promptFor, skillName, onLipsync, fetchLibraryAssets, onMvShotType, onSliceVocal, mvSliceNote, loraNames, globalLoras, loraOverrides, onLoraOverride }: Props) {
  const { minSec, maxSec } = OUTPUT_MODES[mode]
  return (
    <section className="dc-board" aria-label="分鏡主舞台" data-testid="shot-stage">
      <div className="dc-board-head">
        <h2>分鏡主舞台</h2>
        <p>腳本只寫劇情；鏡位、台詞情緒與護欄在出片時自動組進 H3 提示詞。</p>
      </div>
        {mode === 'short_drama' && (
          <button type="button" className="pf-btn pf-btn-ghost" disabled={!shots.some((shot) => shot.selected)} onClick={() => {
            const markdown = buildStoryboardMarkdown(shots, (shot) => ({
              scene: sceneOf?.(shot.id),
              dialogue: dialogues[shot.id] ?? [],
              media: media[shot.id] ?? [],
              prompt: promptFor?.(shot),
            }))
            const url = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }))
            const link = document.createElement('a')
            link.href = url
            link.download = 'VIDEO.md'
            link.click()
            window.setTimeout(() => URL.revokeObjectURL(url), 1000)
          }}>下載分鏡 VIDEO.md</button>
        )}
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
              {scenes && onScene && sceneOf && (() => {
                const pick = sceneOf(shot.id)
                const cur = pick.slot ? scenes[pick.slot - 1] : undefined
                return (
                  <span className="dc-card-scene">
                    <select data-testid="shot-scene" aria-label={`鏡 ${shot.shot_no} 場景`} value={pick.slot} onChange={(e) => onScene(shot.id, { slot: Number(e.target.value) as ShotScene['slot'], reverse: false })}>
                      <option value={0}>無場景</option>
                      {scenes.map((s) => <option key={s.slot} value={s.slot} disabled={!s.main}>場景 {s.slot}{s.main ? '' : '（未定稿）'}</option>)}
                    </select>
                    {cur?.reverse && <label className="dc-card-reverse"><input type="checkbox" data-testid="shot-scene-reverse" checked={pick.reverse} onChange={(e) => onScene(shot.id, { ...pick, reverse: e.target.checked })} /> 含反打角</label>}
                  </span>
                )
              })()}
              <button type="button" className="dc-icon-btn" aria-label={`刪除鏡頭 ${shot.shot_no}`} data-testid="remove-shot" onClick={() => onRemove(shot.id)}>
                <Trash2 size={16} aria-hidden />
              </button>
            </div>
            {musicVideo && onMvShotType && (() => {
              const activeBy = shot.mv ? shot.mv.shotType : 'broll'
              return (
                <div className="dc-mv-card-mode" data-testid="mv-card-mode">
                  {shot.mv && <>
                    <span className="dc-mv-timecode" data-testid="mv-timecode">{mvTimecode(shot.mv.startSec)} – {mvTimecode(shot.mv.endSec)}</span>
                    <span className="dc-mv-capsule" data-testid="mv-section-capsule">{MV_SECTION_LABELS[shot.mv.section] ?? shot.mv.section} · {MV_ENERGY_LABELS[shot.mv.energy] ?? shot.mv.energy}</span>
                  </>}
                  <button type="button" className={activeBy === 'singing' ? 'dc-chip is-active' : 'dc-chip'} aria-pressed={activeBy === 'singing'}
                    data-testid="mv-toggle-singing" onClick={() => onMvShotType(shot.id, 'singing')}>🎤 歌手對唱</button>
                  <button type="button" className={activeBy === 'broll' ? 'dc-chip is-active' : 'dc-chip'} aria-pressed={activeBy === 'broll'}
                    data-testid="mv-toggle-broll" onClick={() => onMvShotType(shot.id, 'broll')}>🎬 視覺空鏡</button>
                  {activeBy === 'singing' && onSliceVocal && shot.mv && (
                    <button type="button" className="dc-chip" data-testid="mv-slice-vocal" onClick={() => onSliceVocal(shot.id)}>切入此段原曲對嘴</button>
                  )}
                  {mvSliceNote?.id === shot.id && <small className={mvSliceNote.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="mv-slice-note">{mvSliceNote.text}</small>}
                </div>
              )
            })()}
            {shot.videoUrl && <>
              <video key={shot.videoUrl} className="dc-shot-video" src={shot.videoUrl} controls preload="metadata"
                muted={mode === 'short_drama' && !musicVideo} aria-label={`鏡 ${shot.shot_no} 成果預覽`} />
              {mode === 'short_drama' && !musicVideo && <small>單鏡預覽預設靜音，可用播放器開啟原生音軌。</small>}
            </>}
            <div className="dc-sec-head"><span>畫面腳本</span>
              {shot.shot_no > 1 && <label className="dc-inherit"><input type="checkbox" data-testid="inherit-prev" checked={!!inherit[shot.id]} onChange={() => onInherit(shot.id)} /> 繼承上鏡尾幀</label>}
            </div>
            <textarea className="dc-card-text" rows={2} value={shot.narration} aria-label={`鏡 ${shot.shot_no} 畫面腳本`} onChange={(e) => onNarration(shot.id, e.target.value)} />
            {promptFor && (
              <details className="dc-skill-fold" data-testid="skill-fold">
                <summary>查看生效 SKILL 提示詞（目前：{skillName || '內建預設'}）</summary>
                <pre className="dc-skill-prompt" data-testid="skill-prompt">{promptFor(shot)}</pre>
              </details>
            )}
            {!musicVideo && <ShotDialogue shotNo={shot.shot_no} lines={dialogues[shot.id] ?? []} castCount={castCount} defaultVoice={defaultVoice} voiceInfo={voiceInfo}
              onLines={(lines) => onDialogues(shot.id, lines)} onCommit={(i) => onCommitLine(shot.id, i)} />}
            <ShotMediaStrip pick={pick} shotNo={shot.shot_no} items={media[shot.id] ?? []} onChange={(items) => onMedia(shot.id, items)} fetchBlocking={fetchBlocking} fetchLibraryAssets={fetchLibraryAssets} />
            {(() => {
              const items = media[shot.id] ?? []
              const followed = blockoutFollowedFields(shot, items)
              const hasVideo = items.some((it) => it.kind === 'video')
              const fields: { field: CameraField; label: string; options: Record<string, string>; parse: (v: unknown) => string | undefined }[] = [
                { field: 'shotSize', label: '鏡頭大小', options: SHOT_SIZES, parse: asShotSize },
                { field: 'cameraAngle', label: '機位角度', options: CAMERA_ANGLES, parse: asCameraAngle },
                { field: 'cameraMovement', label: '運鏡', options: CAMERA_MOVEMENTS, parse: asCameraMovement },
              ]
              return (
                <>
                  <div className="dc-caps" aria-label={`鏡頭 ${shot.shot_no} 鏡位參數`}>
                    {fields.map(({ field, label, options, parse }) => (
                      <label key={field} className={followed.includes(field) ? 'dc-cap is-follow' : isAuto(shot, field) ? 'dc-cap is-prefill' : 'dc-cap'}>
                        <span>{label}</span>
                        <select value={cameraSelectValue(shot, items, field)} onChange={(e) => (hasVideo && onCamera ? onCamera(shot.id, field, e.target.value) : onGrammar(shot.id, { [field]: parse(e.target.value) }))}>
                          {hasVideo && <option value={FOLLOW_BLOCKOUT}>{FOLLOW_BLOCKOUT_LABEL}</option>}
                          <option value="">未標註</option>
                          {Object.entries(options).map(([k, text]) => <option key={k} value={k}>{text}</option>)}
                        </select>
                      </label>
                    ))}
                  </div>
                  {followed.length > 0 && <small className="dc-follow-hint" data-testid="blockout-hint">{FOLLOW_HINT}</small>}
                </>
              )
            })()}
            {onLoraOverride && globalLoras && loraOverrides && (
              <ShotLora shotId={shot.id} shotNo={shot.shot_no} names={loraNames ?? []} global={globalLoras} overrides={loraOverrides} onChange={onLoraOverride} />
            )}
            <div className="dc-card-foot">
              <button type="button" className="dc-chip" data-testid="regen-shot" disabled={regenId !== null} onClick={() => onRegen(shot.id)}>
                <RotateCcw size={14} aria-hidden /> {regenId === shot.id ? '重生成中…' : '重生成此鏡'}
              </button>
              {onLipsync && !!shot.videoUrl && (media[shot.id] ?? []).some((it) => it.kind === 'audio') && (
                <button type="button" className="dc-chip" data-testid="lipsync-refine" onClick={() => onLipsync(shot.id)}>
                  <Mic size={14} aria-hidden /> 對嘴精修
                </button>
              )}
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
              {regenNote?.id === shot.id && <small className={regenNote.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="regen-note">{regenNote.text}</small>}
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
