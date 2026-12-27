import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { WorkspaceDialog } from '../WorkspacePanels'
import { getModelLibraryCatalog } from '../modelLibraryStore'
import type { ModelLibraryCatalog } from '../api'
import { productionVideoModelOptions, resolveProductionModelId } from './productionModelOptions'
import { resolveToolMediaUrl } from '../../../api/tools'
import { ProductionController } from './productionController'
import { productionApi } from './productionClient'
import type { ShotDirectorFields } from './productionApi'
import { deriveStages, failureText, isVideoWrittenBack, shotApprovalStatus, shotExecutionMode, shotIsDispatchable, shotTargetDurationSec, shotAssetIssues, shotAssetsInput, agentSessionStatusLabel, estimateLabel, ESTIMATE_DISCLAIMER, type ShotAssetsResponse, type StageInfo, type ProductionShot } from './productionModel'
import './production.css'
import { ProductionIdentity } from '../../character-identity/CharacterIdentityStatus'
import { LongstoryAndGatePanel } from '../canvas/LongstoryAndGatePanel'

/** 產線面板：四階段狀態 + 單鏡影片（派發／狀態／QC／預覽／取消／重試／恢復）。資料一律來自後端持久化結果。 */
import { CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES, asCameraAngle, asCameraMovement, asShotSize, parseBeatTable, type BeatTable } from '../../../lib/shotGrammar'

import { SIX_SECTION_KEYS, SIX_SECTION_LABELS, EMPTY_SIX_DRAFT, checkSixSectionDraft, draftFromView, parseSixSection, type SixSectionDraft, type SixSectionKey } from '../../../lib/sixSection'
import { SlotAllocationPanel } from './SlotAllocationPanel'
import { MAX_SCENETRANS_CHARS, checkContinuityDraft, checkDialogueDraft, draftFromDialogue, parseContinuity, parseDialogue } from '../../../lib/dialogue'

type GrammarEdit = { shot_size: string; camera_angle: string; camera_movement: string; beat_id: string }
const EMPTY_GRAMMAR: GrammarEdit = { shot_size: '', camera_angle: '', camera_movement: '', beat_id: '' }

export function ProductionPanel({ projectId, canEdit, onClose }: { projectId: number; canEdit: boolean; onClose: () => void }) {
  const controller = useMemo(() => new ProductionController({ api: productionApi }), [])
  const state = useSyncExternalStore(controller.subscribe, controller.getSnapshot)
  // 影片模型一律來自 modelLibrary API（不從總目錄篩選、不寫死檔名路徑）
  const [library, setLibrary] = useState<ModelLibraryCatalog | null>(null)
  const [libraryError, setLibraryError] = useState('')
  useEffect(() => {
    let alive = true
    getModelLibraryCatalog().then((value) => { if (alive) { setLibrary(value); setLibraryError('') } },
      (cause) => { if (alive) setLibraryError(cause instanceof Error ? cause.message : '模型庫讀取失敗') })
    return () => { alive = false }
  }, [])
  const models = useMemo(() => productionVideoModelOptions(library), [library])
  const [modelId, setModelId] = useState('')
  // 每次掛載都（重新）開啟：StrictMode 會模擬卸載後重掛，卸載只作廢在途請求（dispose），重掛必須重新載入
  useEffect(() => { void controller.open(projectId).then(() => controller.refreshSessions()); return () => controller.dispose() }, [controller, projectId])
  useEffect(() => {
    const next = resolveProductionModelId(modelId, models)
    if (next !== modelId) setModelId(next)
  }, [models, modelId])
  // 換模型一律作廢舊估價（估價綁定所選模型；初次掛載無估價時無副作用）
  useEffect(() => { controller.invalidateQuote() }, [controller, modelId])
  const { view, shotId, status } = state
  const shots = view ? Object.values(view.shots).sort((a, b) => a.order - b.order) : []
  const shot = shotId && view ? view.shots[shotId] : null
  const stages = view ? deriveStages(view, shotId, status) : []
  const actions = controller.actions(canEdit, Boolean(modelId))
  const options = { model_id: modelId }
  const failure = failureText(shot, status)

  // 單鏡導演欄位編輯狀態
  const [editMode, setEditMode] = useState<'image' | 'video' | 'skip' | null>(null)
  const [editDuration, setEditDuration] = useState<number | null>(null)
  const [editApproval, setEditApproval] = useState<'draft' | 'approved' | 'retake_requested' | null>(null)
  // H3-1：鏡位三維＋節拍（空字串＝不變更）；保存走 PATCH …/director，後端驗證並回 422/409。
  const [editGrammar, setEditGrammar] = useState<GrammarEdit>(EMPTY_GRAMMAR)
  const [editSix, setEditSix] = useState<SixSectionDraft>(EMPTY_SIX_DRAFT)
  const [sixError, setSixError] = useState<string | null>(null)
  // H3-3：對白（每行 `S1: 台詞` 或 `S1@0-2.5: 台詞`）與跨切連戲（前一鏡＋scenetrans）。
  const [editDialogue, setEditDialogue] = useState('')
  const [editFollows, setEditFollows] = useState('')
  const [editScenetrans, setEditScenetrans] = useState('')
  const [dialogueError, setDialogueError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [assembling, setAssembling] = useState(false)
  const [assembleResult, setAssembleResult] = useState<{ rendered: boolean; output_mp4?: string; missing_assets?: string[] } | null>(null)

  const initEdit = () => {
    if (!shot) return
    setEditMode(shotExecutionMode(shot))
    setEditDuration(shotTargetDurationSec(shot))
    setEditApproval(shotApprovalStatus(shot))
    setEditSix(draftFromView(parseSixSection(shot.six_section)))
    setSixError(null)
    const cont = parseContinuity(shot.continuity)
    setEditDialogue(draftFromDialogue(parseDialogue(shot.dialogue)))
    setEditFollows(cont.status === 'ready' ? cont.follows_shot_id : '')
    setEditScenetrans(cont.status === 'ready' ? cont.scenetrans : '')
    setDialogueError(null)
    setEditGrammar({ shot_size: asShotSize(shot.shot_size) ?? '', camera_angle: asCameraAngle(shot.camera_angle) ?? '', camera_movement: asCameraMovement(shot.camera_movement) ?? '', beat_id: shot.beat_id ?? '' })
  }

  const saveShotDirector = async () => {
    if (!shot || !canEdit) return
    const fields: ShotDirectorFields = {}
    if (editMode !== null) fields.execution_mode = editMode
    if (editDuration !== null) fields.target_duration_sec = editDuration
    if (editApproval !== null) fields.approval_status = editApproval
    if (editGrammar.shot_size) fields.shot_size = editGrammar.shot_size
    if (editGrammar.camera_angle) fields.camera_angle = editGrammar.camera_angle
    if (editGrammar.camera_movement) fields.camera_movement = editGrammar.camera_movement
    if (editGrammar.beat_id) fields.beat_id = editGrammar.beat_id
    // H3-2：六段只在六段皆合法時送出；半填一律擋下（不送半成品、不靜默補空）。
    const six = checkSixSectionDraft(editSix)
    if (six.kind === 'incomplete') {
      setSixError(`六段必須全部填寫：${six.bad.map((k) => SIX_SECTION_LABELS[k]).join('、')} 缺漏或不合法`)
      return
    }
    setSixError(null)
    if (six.kind === 'ok') fields.six_section = six.value
    // H3-3：對白／連戲經檢查後才送；非法行或半填連戲一律擋下（後端仍 fail-closed 驗證）。
    const dlg = checkDialogueDraft(editDialogue, parseDialogue(shot.dialogue).status !== 'not_built')
    if (dlg.kind === 'error') {
      setDialogueError(`對白第 ${dlg.lines.join('、')} 行格式或內容不合法（格式：S1: 台詞 或 S1@0-2.5: 台詞，不可含 < >）`)
      return
    }
    const cont = checkContinuityDraft(editFollows, editScenetrans, parseContinuity(shot.continuity).status !== 'not_built')
    if (cont.kind === 'error') {
      setDialogueError(cont.message)
      return
    }
    setDialogueError(null)
    if (dlg.kind === 'ok') fields.dialogue = dlg.value
    if (cont.kind === 'ok') fields.continuity = cont.value
    setSaving(true)
    try {
      await productionApi.updateShotDirector(projectId, shot.shot_id, fields)
      setSaving(false)
      initEdit()
      await controller.reload()
    } catch (cause) {
      setSaving(false)
      // eslint-disable-next-line no-console
      console.error('update shot director fields failed', cause)
    }
  }

  const dispatchAllApproved = async () => {
    if (!view || !canEdit || state.busy) return
    const dispatchable = shots.filter(s => shotIsDispatchable(s) && s.previs)
    if (!dispatchable.length) return
    setSaving(true)
    try {
      for (const _shot of dispatchable) {
        await controller.generate({ model_id: modelId })
        // 等待畫面重載後再處理下一鏡，避免 client_request_id 衝突
        await controller.reload()
      }
    } finally {
      setSaving(false)
    }
  }

  const assembleEpisode = async () => {
    if (!view || !canEdit || state.busy) return
    const dispatchable = shots.filter(s => shotIsDispatchable(s))
    if (!dispatchable.length) return
    setAssembling(true)
    setAssembleResult(null)
    try {
      const result = await productionApi.assembleEpisode(projectId, { render_mp4: true })
      setAssembleResult({
        rendered: result.rendered,
        output_mp4: result.output_mp4,
        missing_assets: result.missing_assets,
      })
      await controller.reload()
    } catch (cause) {
      // eslint-disable-next-line no-console
      console.error('assemble episode failed', cause)
      setAssembleResult({ rendered: false, missing_assets: [] })
    } finally {
      setAssembling(false)
    }
  }

  return <WorkspaceDialog title="影片产线" kind="production" onClose={onClose}>
    <div className="pf-production" data-project-id={projectId}>
      {state.loading && <p className="pf-muted" role="status">正在读取产线状态…</p>}
      {state.error && <p role="alert" className="pf-production-error">{state.error}</p>}
      {state.notice && <p role="status" className="pf-production-notice">{state.notice}</p>}
      {view && <SessionStrip state={state} canEdit={canEdit} controller={controller} />}
      {view && !shots.length && <p className="pf-muted">项目还没有分镜。资产确认、分镜与 3D 预演目前由导演 Agent / MCP 工具写入；写入后此处会显示。</p>}
      {view && shots.length > 0 && <>
        <ol className="pf-production-stages" aria-label="四阶段">{stages.map((stage, index) => <StageCard key={stage.key} index={index + 1} stage={stage} />)}</ol>
        <div className="pf-production-body">
          <nav className="pf-production-shots" aria-label="镜头列表">
            {shots.map((item) => <button key={item.shot_id} type="button" aria-pressed={item.shot_id === shotId} onClick={() => { void controller.selectShot(item.shot_id); initEdit() }}>
              <b>{item.shot_id}</b><span>{item.title}</span><small>r{item.revision}{item.stale ? ' · 过期' : ''}{item.approval_status ? ` · ${item.approval_status}` : ''}{item.execution_mode ? ` · ${item.execution_mode}` : ''}</small>
            </button>)}
          </nav>
          {shot && <section className="pf-production-detail" aria-label="镜头详情">
            <ShotInfo shot={shot} view={view} shotAssets={state.shotAssets} assetsError={state.assetsError} />
            <DirectorFields
              shot={shot}
              canEdit={canEdit}
              mode={editMode} duration={editDuration} approval={editApproval}
              onModeChange={setEditMode} onDurationChange={setEditDuration} onApprovalChange={setEditApproval}
              grammar={editGrammar} onGrammarChange={(patch) => setEditGrammar((cur) => ({ ...cur, ...patch }))}
              beats={parseBeatTable(view?.beats)}
              six={editSix} sixError={sixError} onSixChange={(key, value) => setEditSix((cur) => ({ ...cur, [key]: value }))}
              dialogue={editDialogue} onDialogueChange={setEditDialogue}
              follows={editFollows} onFollowsChange={setEditFollows}
              scenetrans={editScenetrans} onScenetransChange={setEditScenetrans}
              earlierShots={shots.filter((s) => s.order < shot.order).map((s) => s.shot_id)} dialogueError={dialogueError}
              onInit={initEdit} onSave={saveShotDirector} saving={saving} />
            <SlotAllocationPanel raw={shot.reference_slots} />
            <VideoSection shot={shot} />
            <div className="pf-production-controls">
              <label>视频模型<select value={modelId} onChange={(e) => setModelId(e.target.value)} disabled={state.busy}>{models.map((m) => <option key={m.id} value={m.id} disabled={m.disabled} title={m.hint}>{m.label}{m.disabled ? `（${m.hint}）` : ''}</option>)}</select>{libraryError && <small role="alert"> {libraryError}</small>}</label>
              <div className="pf-production-buttons">
                <button type="button" disabled={!canEdit || state.busy || state.quoting || !modelId} title={!modelId ? '請先選擇視頻模型' : ''} onClick={() => void controller.quoteCurrentShot(modelId)}>{state.quoting ? '估價中…' : '估價'}</button>
                <button type="button" className="pf-primary" disabled={!actions.generate.enabled} title={actions.generate.reason} onClick={() => void controller.generate(options)}>生成视频</button>
                <button type="button" className="pf-primary" disabled={!canEdit || state.busy || !shots.some(s => shotIsDispatchable(s) && s.previs)} onClick={() => void dispatchAllApproved()}>只派發已核准鏡頭</button>
                <button type="button" className="pf-primary" disabled={!canEdit || state.busy || assembling} onClick={() => void assembleEpisode()}>🎬 一鍵合成成片 MP4</button>
                <button type="button" disabled={!actions.cancel.enabled} title={actions.cancel.reason} onClick={() => { if (window.confirm('取消该镜头进行中的视频任务？')) void controller.cancel() }}>取消</button>
                <button type="button" disabled={!actions.retry.enabled} title={actions.retry.reason} onClick={() => void controller.retry(options)}>{actions.retry.mode === 'recover_giveup' ? '恢复' : '重试'}</button>
              </div>
              {state.quote && state.quoteShotId === shot.shot_id && state.quoteModelId === modelId && state.quoteDurationSec === shotTargetDurationSec(shot) && <div className="pf-production-quote" role="status">
                <b>生成前估價（{shot.shot_id}，{state.quoteDurationSec} 秒）</b><span>{estimateLabel(state.quote)}</span>
                <small>{ESTIMATE_DISCLAIMER}</small>
              </div>}
              {state.quoteError && <p role="alert" className="pf-production-error">{state.quoteError}</p>}
              {[actions.generate, actions.cancel, actions.retry].some((a) => a.reason) && <small className="pf-muted pf-production-reasons">{!actions.generate.enabled && `生成：${actions.generate.reason}　`}{!actions.cancel.enabled && shot.video_task && `取消：${actions.cancel.reason}　`}{!actions.retry.enabled && shot.video_task && `重试：${actions.retry.reason}`}</small>}
              {assembleResult && <div className="pf-production-assemble-result">
                {assembleResult.rendered && assembleResult.output_mp4 && <>
                  <b className="pf-good">✅ 成片已合成</b>
                  <small>輸出：{assembleResult.output_mp4}</small>
                </>}
                {!assembleResult.rendered && assembleResult.missing_assets && assembleResult.missing_assets.length > 0 && <>
                  <b className="pf-warn">⚠️ 素材缺失，未渲染</b>
                  <small>缺少：{assembleResult.missing_assets.join('、')}</small>
                </>}
                {!assembleResult.rendered && (!assembleResult.missing_assets || assembleResult.missing_assets.length === 0) && <>
                  <b className="pf-warn">⚠️ 合成未完成</b>
                  <small>請確認鏡頭皆已核准且具備可讀媒體檔。</small>
                </>}
              </div>}
            </div>
            {failure && <div className="pf-production-failure" role="alert"><b>失败详情</b><p>{failure}</p>{status?.failure && <small>分类：{status.failure.category} · {status.failure.retryable ? '可重试' : '不可重试，需调整请求'}</small>}</div>}
            {status?.task && <dl className="pf-production-meta">
              <dt>任务</dt><dd>{status.task.task_id} · 第 {status.task.attempt} 次{status.task.retry_of ? ` · 重试自 ${status.task.retry_of}` : ''}</dd>
              <dt>任务状态</dt><dd>{status.task.status}{status.task.provider_status ? ` / ${status.task.provider_status}` : ''}</dd>
              {status.upstream && <><dt>上游</dt><dd>{status.upstream.provider_task_id || '尚未提交'} · {status.upstream.terminated ? '已终止' : '运行中/未确认终止'}{status.upstream.lease_state ? ` · GPU ${status.upstream.lease_state}` : ''}</dd></>}
              <dt>计费 / 操作者</dt><dd>项目所有者 #{status.task.billing_owner_id} / 用户 #{status.task.operator_user_id}</dd>
            </dl>}
          </section>}
        </div>
      </>}
      <details className="pf-production-advanced" style={{ marginTop: 12 }}>
        <summary>長篇接力 · 9 圖參考鎖定 · 配音字幕 · 5090 GPU 閘門</summary>
        <LongstoryAndGatePanel projectId={projectId} />
      </details>
    </div>
  </WorkspaceDialog>
}

/** Agent 會話狀態條：列表＋目前會話＋快速重新連線（建立新會話）。 */
function SessionStrip({ state, canEdit, controller }: { state: ReturnType<ProductionController['getSnapshot']>; canEdit: boolean; controller: ProductionController }) {
  return <section className="pf-production-sessions" aria-label="Agent 會話">
    <div className="pf-production-sessions-head">
      <b>Agent 會話</b>
      <button type="button" disabled={!canEdit || state.busy} onClick={() => void controller.reconnectSession()}>重新連線</button>
    </div>
    {state.sessionsError && <p role="alert" className="pf-production-error">會話讀取失敗：{state.sessionsError}</p>}
    {!state.sessions.length && !state.sessionsError && <p className="pf-muted">尚未建立 Agent 會話。</p>}
    <ul className="pf-production-session-list">
      {state.sessions.map((s) => <li key={s.id}>
        <button type="button" aria-pressed={s.id === state.activeSessionId} disabled={state.busy} onClick={() => controller.selectSession(s.id)}>
          <b>{s.title}</b><span>{agentSessionStatusLabel(s.status)}</span>{s.model_id && <small>{s.model_id}</small>}
        </button>
      </li>)}
    </ul>
  </section>
}

function StageCard({ stage, index }: { stage: StageInfo; index: number }) {
  const names = { assets: '资产确认', storyboard: '分镜', previs: 'Director3D 预演', video: '视频生成' } as const
  return <li className={`pf-stage is-${stage.state.toLowerCase()}`} data-stage={stage.key} data-state={stage.state}>
    <span className="pf-stage-no">{index}</span><b>{names[stage.key]}</b><em>{stage.label}</em><small>{stage.detail}</small>
  </li>
}

function ShotInfo({ shot, view, shotAssets, assetsError }: { shot: ProductionShot; view: NonNullable<ReturnType<ProductionController['getSnapshot']>['view']>; shotAssets: ShotAssetsResponse | null; assetsError: string }) {
  // 資產一律取自後端單鏡資產端點；尚未載入／讀取失敗時明示，不在前端自行組合鏡頭與視圖資產表
  const input = shotAssets && shotAssets.shot_id === shot.shot_id ? shotAssetsInput(shotAssets) : null
  const issues = input ? shotAssetIssues(input.shot, input.assets) : { missing: [], unconfirmed: [], outdated: [] }
  return <div className="pf-production-shotinfo">
    <h3>{shot.shot_id} · {shot.title}</h3>
    <p>{shot.prompt}</p>
    {!input && <p className="pf-muted" role={assetsError ? 'alert' : undefined} data-assets-state={assetsError ? 'error' : 'loading'}>{assetsError ? `资产读取失败：${assetsError}` : '资产载入中…'}</p>}
    {input && <ul className="pf-production-assets">{input.shot.asset_ids.map((id) => {
      const asset = input.assets[id]
      const warn = issues.missing.includes(id) ? '缺少' : issues.unconfirmed.includes(id) ? '待确认' : issues.outdated.includes(id) ? '版本过期' : '已确认'
      return <li key={id}>{asset ? `${asset.name}（${asset.kind}）v${asset.revision}` : id}<em data-warn={warn !== '已确认'}>{warn}</em>{asset && <ProductionIdentity asset={asset} version={view.document_version} />}</li>
    })}</ul>}
    {shot.previs && <p className="pf-production-previs"><img alt={`${shot.shot_id} Previs`} src={resolveToolMediaUrl(shot.previs.artifact_url) || shot.previs.artifact_url} /><small>SHA256 {shot.previs.sha256}<br />分镜修订 r{shot.previs.storyboard_revision}{shot.previs.stale ? ` · 已过期：${shot.previs.stale_reason}` : ''}</small></p>}
  </div>
}

function DirectorFields({
  grammar, onGrammarChange, beats, six, sixError, onSixChange,
  dialogue, onDialogueChange, follows, onFollowsChange, scenetrans, onScenetransChange, earlierShots, dialogueError, shot, canEdit, mode, duration, approval, onModeChange, onDurationChange, onApprovalChange, onSave, saving,
}: {
  shot: ProductionShot; canEdit: boolean
  mode: 'image' | 'video' | 'skip' | null; duration: number | null; approval: 'draft' | 'approved' | 'retake_requested' | null
  onModeChange: (v: 'image' | 'video' | 'skip' | null) => void; onDurationChange: (v: number | null) => void; onApprovalChange: (v: 'draft' | 'approved' | 'retake_requested' | null) => void
  grammar: GrammarEdit; onGrammarChange: (patch: Partial<GrammarEdit>) => void; beats: BeatTable
  six: SixSectionDraft; sixError: string | null; onSixChange: (key: SixSectionKey, value: string) => void
  dialogue: string; onDialogueChange: (v: string) => void
  follows: string; onFollowsChange: (v: string) => void; scenetrans: string; onScenetransChange: (v: string) => void
  earlierShots: string[]; dialogueError: string | null
  onInit: () => void; onSave: () => void; saving: boolean
}) {
  const durationOptions = [4, 6, 8]
  return <fieldset disabled={!canEdit || saving} className="pf-production-director">
    <legend>导演审批与派发</legend>
    <div className="pf-production-director-row">
      <label>执行模式
        <select value={mode ?? shotExecutionMode(shot)} onChange={(e) => onModeChange((e.target.value as any))} disabled={!canEdit || saving}>
          <option value="image">先生图 image</option>
          <option value="video">生影片 video</option>
          <option value="skip">跳过 skip</option>
        </select>
      </label>
      <label>目标秒数
        <input type="number" min="2" max="15" step="0.5" value={duration ?? shotTargetDurationSec(shot)} onChange={(e) => onDurationChange(Number(e.target.value))} disabled={!canEdit || saving} />
        {durationOptions.map((sec) => <button key={sec} type="button" disabled={!canEdit || saving} onClick={() => onDurationChange(sec)}>{sec}s</button>)}
      </label>
      <label>审批状态
        <select value={approval ?? shotApprovalStatus(shot)} onChange={(e) => onApprovalChange((e.target.value as any))} disabled={!canEdit || saving}>
          <option value="draft">草稿 draft</option>
          <option value="approved">✅ 核准 approved</option>
          <option value="retake_requested">🔄 重拍 retake_requested</option>
        </select>
      </label>
      <label>镜头大小
        <select value={grammar.shot_size} onChange={(e) => onGrammarChange({ shot_size: e.target.value })} disabled={!canEdit || saving}>
          <option value="">未标注</option>
          {Object.entries(SHOT_SIZES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      <label>机位角度
        <select value={grammar.camera_angle} onChange={(e) => onGrammarChange({ camera_angle: e.target.value })} disabled={!canEdit || saving}>
          <option value="">未标注</option>
          {Object.entries(CAMERA_ANGLES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      <label>运镜
        <select value={grammar.camera_movement} onChange={(e) => onGrammarChange({ camera_movement: e.target.value })} disabled={!canEdit || saving}>
          <option value="">未标注</option>
          {Object.entries(CAMERA_MOVEMENTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      <label>所属节拍
        <select value={grammar.beat_id} onChange={(e) => onGrammarChange({ beat_id: e.target.value })} disabled={!canEdit || saving || beats.status !== 'ready'}>
          <option value="">{beats.status === 'ready' ? '未绑定' : '尚未建立节拍表'}</option>
          {beats.status === 'ready' && beats.beats.map((b) => <option key={b.beat_id} value={b.beat_id}>{b.sequence}. {b.summary}</option>)}
        </select>
      </label>
      <fieldset className="pf-production-six-section">
        <legend>H3 六段 Prompt（須六段全填；未建時不會產出 prompt）</legend>
        {SIX_SECTION_KEYS.map((key) => (
          <label key={key}>{SIX_SECTION_LABELS[key]}（{key}）
            <textarea rows={2} maxLength={2000} value={six[key]} onChange={(e) => onSixChange(key, e.target.value)} disabled={!canEdit || saving} />
          </label>
        ))}
        {sixError && <p role="alert" className="pf-error">{sixError}</p>}
      </fieldset>
      <fieldset className="pf-production-dialogue">
        <legend>H3 對白與連戲（對白須先綁節拍；連戲只能接順序在前的鏡頭）</legend>
        <label>對白（每行 S1: 台詞，或 S1@0-2.5: 台詞；清空＝移除）
          <textarea rows={3} value={dialogue} onChange={(e) => onDialogueChange(e.target.value)} disabled={!canEdit || saving} />
        </label>
        <label>連戲：接續前一鏡
          <select value={follows} onChange={(e) => onFollowsChange(e.target.value)} disabled={!canEdit || saving}>
            <option value="">（無）</option>
            {earlierShots.map((id) => <option key={id} value={id}>{id}</option>)}
          </select>
        </label>
        <label>scenetrans（同場／同光／同服裝等連續性描述）
          <textarea rows={2} maxLength={MAX_SCENETRANS_CHARS} value={scenetrans} onChange={(e) => onScenetransChange(e.target.value)} disabled={!canEdit || saving} />
        </label>
        {dialogueError && <p role="alert" className="pf-error">{dialogueError}</p>}
      </fieldset>
      <button type="button" className="pf-primary" disabled={!canEdit || saving} onClick={onSave}>{saving ? '保存中…' : '保存导演字段'}</button>
    </div>
    <p className="pf-production-director-hint">
      仅 approval_status=approved 且 execution_mode≠skip 的镜头会被「只派發已核准鏡頭」派发；草稿与跳过一律不派发。
    </p>
  </fieldset>
}

function VideoSection({ shot }: { shot: ProductionShot }) {
  const task = shot.video_task, video = shot.video
  const url = video?.output_url ? resolveToolMediaUrl(video.output_url) || video.output_url : ''
  const qc = video?.qc_status || (task?.status === 'qc_failed' ? 'FAIL' : '—')
  return <div className="pf-production-video">
    <div className="pf-production-qc" data-qc={qc}><b>QC</b><span>{qc}</span>{task && <span>任务状态 {task.status}</span>}</div>
    {task?.status === 'qc_failed' && Boolean(task.qc_report) && <pre className="pf-production-report">{JSON.stringify(task.qc_report, null, 2)}</pre>}
    {url && isVideoWrittenBack(shot) ? <video controls preload="metadata" src={url} aria-label={`${shot.shot_id} 成片`} /> : <p className="pf-muted">{video && !isVideoWrittenBack(shot) ? '成片未通过 QC 或已过期，不提供播放。' : '尚无通过 QC 的成片。'}</p>}
  </div>
}
