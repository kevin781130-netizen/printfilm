// W4371：逐鏡精修——點一鏡 → 看靜幀 → 改旁白時間點／相機 → 只重算這一鏡 → 重新串成整支。
import { useState } from 'react'
import { API_BASE } from '../../api/client'
import { createShotPlan, renderShots, saveShot, shotStill, voiceShots } from '../../api/tools'
import type { ShotApiFailure } from '../../api/tools'
import { changedShotIds, objectLabel, planRequest, QWEN3_VOICES, SHOT_OBJECTS, splitSentences, validateShotDraft } from '../../lib/codeVideoShots'
import type { PlanShot, ShotCue, ShotPlan, ShotScene } from '../../lib/codeVideoShots'
import type { ScienceSegment } from '../../lib/codeVideoWorkbench'

const FAIL: Record<string, string> = {
  ENGINE_UNAVAILABLE: '本機逐鏡引擎未設定。',
  ENGINE_TIMEOUT: '渲染逾時，請重試。',
  INPUT_INVALID: '這一鏡的設定引擎不接受',
  ENGINE_FAILED: '引擎執行失敗',
  VOICE_FAILED: '配音失敗',
}
const failText = (r: ShotApiFailure) => `${FAIL[r.code] ?? '操作失敗'}${r.detail ? `：${r.detail}` : ''}`
const isFail = (r: unknown): r is ShotApiFailure => !!r && typeof r === 'object' && (r as { ok?: unknown }).ok === false

type Props = { topic: string; segments: ScienceSegment[] }

function draftOf(shot: PlanShot): { cues: ShotCue[]; zoom: [number, number]; pan: [number, number] } {
  const lines = splitSentences(shot.narration)
  const cues = lines.map((_, i) => shot.cues?.[i] ?? { atSec: Math.round((i * shot.durationSec / lines.length) * 100) / 100, starts: [] })
  return { cues, zoom: shot.camera?.zoom ?? [1.05, 1.14], pan: shot.camera?.pan ?? [0, 0] }
}

export default function CodeVideoShotsPanel({ topic, segments }: Props) {
  const [plan, setPlan] = useState<ShotPlan | null>(null)
  const [selectedId, setSelectedId] = useState('')
  const [draft, setDraft] = useState<ReturnType<typeof draftOf> | null>(null)
  const [stillAt, setStillAt] = useState(3)
  const [stillUrl, setStillUrl] = useState('')
  const [voiceEngine, setVoiceEngine] = useState<'windows_sapi' | 'qwen3_local'>('windows_sapi')
  const [qwenVoice, setQwenVoice] = useState<string>('Vivian')
  const [busy, setBusy] = useState('')
  const [message, setMessage] = useState('')
  const [changed, setChanged] = useState<string[] | null>(null)
  const selected = plan?.shots.find((s) => s.id === selectedId) ?? null

  async function run<T>(label: string, fn: () => Promise<T | ShotApiFailure>, done: (r: T) => void) {
    setBusy(label); setMessage('')
    try {
      const r = await fn()
      if (isFail(r)) setMessage(failText(r))
      else done(r as T)
    } catch (e) {
      setMessage(e instanceof Error ? e.message : '連線失敗')
    } finally {
      setBusy('')
    }
  }

  function adopt(next: ShotPlan, keep = selectedId) {
    setPlan(next)
    const shot = next.shots.find((s) => s.id === keep)
    if (shot) setDraft(draftOf(shot))
  }

  function pick(shot: PlanShot) {
    setSelectedId(shot.id); setDraft(draftOf(shot)); setStillUrl(''); setChanged(null)
  }

  const create = () => run('建立逐鏡方案', () => createShotPlan<ShotPlan>(planRequest(topic, segments)), (r) => {
    setSelectedId(''); setDraft(null); setStillUrl(''); setChanged(null); setPlan(r)
  })

  const voice = () => plan && run('配音並自動對時', () => voiceShots<ShotPlan>(plan.plan_id, voiceEngine === 'qwen3_local' ? { engine: voiceEngine, voice: qwenVoice } : { engine: voiceEngine }), (r) => {
    adopt(r)
    setMessage(`已用本機配音對時（${voiceEngine === 'qwen3_local' ? `Qwen3 ${qwenVoice}` : 'Windows'}）：${(r.cues_changed ?? []).length} 鏡的旁白時間點已更新${r.fitted?.length ? `，${r.fitted.length} 鏡依配音延長` : ''}。`)
  })

  const still = () => plan && selected && run('出靜幀', () => shotStill(plan.plan_id, selected.id, stillAt), (r) => setStillUrl(API_BASE + r.url))

  async function save(): Promise<boolean> {
    if (!plan || !selected || !draft) return false
    const checked = validateShotDraft(selected as ShotScene, { cues: draft.cues, camera: { zoom: draft.zoom, pan: draft.pan } })
    if (!checked.ok) { setMessage(checked.error); return false }
    let ok = false
    await run('儲存此鏡', () => saveShot<ShotScene>(plan.plan_id, selected.id, checked.patch), (r) => {
      ok = true
      setPlan({ ...plan, shots: plan.shots.map((s) => (s.id === selected.id ? { ...s, ...r.scene, stale: true } : s)) })
      setMessage('已儲存此鏡，尚未重算。')
    })
    return ok
  }

  const afterRender = (before: PlanShot[]) => (r: ShotPlan) => {
    setChanged(changedShotIds(before, r.shots))
    adopt(r)
    setMessage(`本次重算：${(r.rendered ?? []).join('、') || '無'}；沿用未變：${(r.skipped ?? []).join('、') || '無'}。`)
  }
  const renderAll = () => plan && run('重新串成整支', () => renderShots<ShotPlan>(plan.plan_id, {}), afterRender(plan.shots))
  const renderOne = () => plan && selected && run('只重算此鏡', () => renderShots<ShotPlan>(plan.plan_id, { only: selected.id }), afterRender(plan.shots))

  async function saveAndRender() {
    if (await save()) await renderOne()
  }

  const setCue = (i: number, patch: Partial<ShotCue>) => draft && setDraft({ ...draft, cues: draft.cues.map((c, j) => (j === i ? { ...c, ...patch } : c)) })
  const lines = selected ? splitSentences(selected.narration) : []
  const disabled = Boolean(busy)

  return <section className="cv-shots" aria-label="逐鏡精修">
    <header className="cv-shots__bar">
      <h2>4. 逐鏡精修</h2>
      <div className="cv-controls">
        <button type="button" disabled={disabled || !topic.trim()} onClick={() => void create()}>建立逐鏡方案</button>
        <label>配音引擎<select value={voiceEngine} disabled={disabled} aria-label="配音引擎"
          onChange={(e) => setVoiceEngine(e.target.value as 'windows_sapi' | 'qwen3_local')}>
          <option value="windows_sapi">Windows 配音</option>
          <option value="qwen3_local">Qwen3 本機</option>
        </select></label>
        {voiceEngine === 'qwen3_local' && <label>Qwen3 音色<select value={qwenVoice} disabled={disabled} aria-label="Qwen3 音色"
          onChange={(e) => setQwenVoice(e.target.value)}>
          {QWEN3_VOICES.map((v) => <option key={v} value={v}>{v}</option>)}
        </select></label>}
        <button type="button" disabled={disabled || !plan} onClick={() => void voice()}>配音並自動對時</button>
        <button type="button" disabled={disabled || !plan} onClick={() => void renderAll()}>重新串成整支</button>
      </div>
      {busy && <span className="cv-shots__busy" role="status">{busy}中…</span>}
    </header>
    {message && <p className="cv-shots__msg" role="alert">{message}</p>}
    {plan && <ol className="cv-shots__list">
      {plan.shots.map((s, i) => <li key={s.id}>
        <button type="button" aria-pressed={s.id === selectedId} disabled={disabled} onClick={() => pick(s)} data-shot={s.id}
          className={`cv-shots__card${s.id === selectedId ? ' is-active' : ''}${changed?.includes(s.id) ? ' is-changed' : ''}`}>
          <strong>第 {i + 1} 鏡 · {s.title}</strong>
          <span>{s.durationSec} 秒 · {s.stale ? '待重算' : '已出片'}{changed?.includes(s.id) ? ' · 剛重算' : ''}</span>
        </button>
      </li>)}
    </ol>}
    {selected && draft && <div className="cv-shots__detail">
      <div className="cv-shots__still">
        {stillUrl ? <img src={stillUrl} alt={`${selected.title} 靜幀`} /> : <div className="cv-shots__ph">尚未出靜幀</div>}
        <div className="cv-controls">
          <label>預覽秒數<input type="number" step={0.1} min={0} max={selected.durationSec} value={stillAt}
            onChange={(e) => setStillAt(Number(e.target.value))} /></label>
          <button type="button" disabled={disabled} onClick={() => void still()}>出靜幀</button>
        </div>
        {selected.video_url && <video controls preload="metadata" src={API_BASE + selected.video_url} aria-label="此鏡影片" />}
      </div>
      <div className="cv-shots__edit">
        <h3>旁白時間點</h3>
        {draft.cues.map((c, i) => <fieldset key={i} className="cv-shots__cue">
          <legend>第 {i + 1} 句：{lines[i] ?? '（額外觸發點）'}</legend>
          <label>開始秒數<input type="number" step={0.01} min={0} value={c.atSec} aria-label={`第 ${i + 1} 句開始秒數`}
            onChange={(e) => setCue(i, { atSec: Number(e.target.value) })} /></label>
          <div className="cv-shots__objs">{SHOT_OBJECTS[selected.visual].map((o) => <label key={o}>
            <input type="checkbox" checked={c.starts.includes(o)}
              onChange={(e) => setCue(i, { starts: e.target.checked ? [...c.starts, o] : c.starts.filter((x) => x !== o) })} />
            {objectLabel(o)}
          </label>)}</div>
        </fieldset>)}
        <h3>相機</h3>
        <div className="cv-shots__cam">
          <label>起始倍率<input type="number" step={0.01} min={1} max={2} value={draft.zoom[0]} onChange={(e) => setDraft({ ...draft, zoom: [Number(e.target.value), draft.zoom[1]] })} /></label>
          <label>結束倍率<input type="number" step={0.01} min={1} max={2} value={draft.zoom[1]} onChange={(e) => setDraft({ ...draft, zoom: [draft.zoom[0], Number(e.target.value)] })} /></label>
          <label>水平平移<input type="number" step={1} min={-200} max={200} value={draft.pan[0]} onChange={(e) => setDraft({ ...draft, pan: [Number(e.target.value), draft.pan[1]] })} /></label>
          <label>垂直平移<input type="number" step={1} min={-200} max={200} value={draft.pan[1]} onChange={(e) => setDraft({ ...draft, pan: [draft.pan[0], Number(e.target.value)] })} /></label>
        </div>
        <div className="cv-controls">
          <button type="button" disabled={disabled} onClick={() => void save()}>儲存此鏡</button>
          <button type="button" disabled={disabled} onClick={() => void saveAndRender()}>儲存並只重算此鏡</button>
          <button type="button" disabled={disabled} onClick={() => void renderOne()}>只重算此鏡</button>
        </div>
      </div>
    </div>}
    {plan?.full_url && <div className="cv-shots__full">
      <h3>整支（逐鏡串接{plan.audio_url ? '＋配音' : ''}）</h3>
      <video controls preload="metadata" src={API_BASE + plan.full_url} aria-label="整支影片" />
    </div>}
  </section>
}
