import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { dramaApi } from '../../api/drama'
import { loadCatalog } from '../../hooks/useMediaModelsCatalog'
import type { MediaModelsCatalog } from '../../api'
import { printfilmStudioApi as studio } from '../printfilm-studio/api'
import { WorkspaceDialog } from '../printfilm-studio/WorkspacePanels'
import { readNodeDefaults } from '../printfilm-studio/workspacePreferences'
import '../printfilm-studio/workspaceChrome.css'
import { editLockRequestHeaders } from '../teams/editLocks'
import { CharacterSheetPreview } from './CharacterSheetPreview'
import { bindCommand, bindingsAt, bindingStatus, identityLabel, latestBindings, sheetPrompt, targetLabel, unbindCommand, type Identity, type Role, type Target } from './identity'
import { publishIdentity } from './identityStore'
import { generateSheet, generatedFile, inspectSheet } from './media'
import './identity.css'

type Options = { model?: string; resolution?: string; writable?: boolean; target?: Target; prepare?: (target: Target) => Promise<Target> }
type Props = Options & { role: Role; close: () => void }

function message(e: unknown) {
  return e instanceof Error ? e.message : '请求未完成，请重试'
}

/** 角色定型共用对话框：单张三视图生成/上传、整图核对、锁定、版本历史与镜头绑定。 */
export function CharacterIdentityDialog({ role, close, target, prepare, model, resolution, writable = true }: Props) {
  const pid = role.project_id
  // 从其他对话框（如产线面板）打开时挂在其内部，Esc 只关闭最上层，不会连带关闭外层。
  const [host] = useState<Element>(() => [...document.querySelectorAll('dialog[open]')].at(-1) ?? document.querySelector('.pf-studio-shell') ?? document.body)
  const [state, setState] = useState<Identity>()
  const [revision, selectRevision] = useState(0)
  const [look, selectLook] = useState('')
  const [catalog, setCatalog] = useState<MediaModelsCatalog>()
  const [catalogError, setCatalogError] = useState('')
  const [choice, setChoice] = useState('')
  const [appearance, describe] = useState('')
  const [costume, dress] = useState('')
  const [style, setStyle] = useState('')
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [confirmed, confirm] = useState(false)
  const [readOnly, setReadOnly] = useState(true)
  const [task, setTask] = useState('')
  const [reload, refresh] = useState(0)
  /* retryFile 上传或入库失败时保留原文件；checkedSheet 为已与后端摘要比对一致的母版 */
  const [retryFile, setRetryFile] = useState<File>()
  const [checkedSheet, setCheckedSheet] = useState('')
  const operation = useRef<AbortController | null>(null)
  const history = state?.looks?.[look] || []
  const item = history.find(r => r.look_revision === revision)
  const sheet = item?.canonical_sheet
  const current = state?.locked_revisions?.[look]
  const editable = writable && !readOnly && !conflict
  const models = (catalog?.image_models ?? []).filter(m => m.available !== false)
  const selected = models.find(m => m.id === choice)
  const sizes = selected?.available_resolutions ?? selected?.allowed_resolutions ?? []
  const size = (resolution && sizes.includes(resolution) ? resolution : sizes[0]) || selected?.defaults?.resolution
  const ratios = selected?.allowed_aspect_ratios ?? []
  const ratio = ['16:9','3:2','4:3','21:9'].find(r => ratios.includes(r))
  const sheetKey = sheet ? sheet.asset_id + ':' + sheet.sha256 : ''
  const ready = !!sheet && checkedSheet === sheetKey
  const onReady = useCallback((ok: boolean) => setCheckedSheet(ok ? sheetKey : ''), [sheetKey])
  const source = role.name || '角色 #' + role.id
  const headers = () => editLockRequestHeaders({ projectId: pid, type: 'asset', resourceId: role.id })

  function choose(data: Identity, id: string, index?: number) {
    const row = index ? data.looks?.[id]?.find(r => r.look_revision === index) : data.looks?.[id]?.at(-1)
    selectLook(id)
    selectRevision(row?.look_revision || 0)
    describe(row?.appearance ?? '')
    dress(row?.costume ?? '')
    setStyle(row?.style ?? '')
    confirm(false)
    setNotice('')
  }

  useEffect(() => {
    let live = true
    setError('')
    setState(undefined)
    setTask('')
    setRetryFile(undefined)
    Promise.all([dramaApi.identity(role.id), dramaApi.getProject(pid)]).then(([data, project]) => {
      if (!live) return
      setReadOnly(!!project.team_id)
      setConflict(false)
      setState(data)
      publishIdentity(role.id, data)
      choose(data, Object.keys(data.looks ?? {})[0] ?? '')
    }).catch(e => { if (live) setError(message(e)) })
    return () => { live = false; operation.current?.abort() }
  }, [pid, role.id, reload])

  useEffect(() => {
    let live = true
    loadCatalog().then(data => {
      if (!live) return
      setCatalog(data)
      // 依次沿用入口所选、节点默认与平台默认模型；都不可用时由用户手动选择。
      const usable = [model, readNodeDefaults().image, data.defaults?.image_model].find(id => id && data.image_models.some(m => m.id === id && m.available !== false))
      setChoice(current => current || usable || '')
    }).catch(e => { if (live) setCatalogError(message(e)) })
    return () => { live = false }
  }, [model])

  async function run(label: string, action: (signal: AbortSignal) => Promise<void>) {
    if (operation.current || !editable || !state) return
    const ctrl = new AbortController()
    operation.current = ctrl
    setBusy(label)
    setError('')
    setNotice('')
    try { await action(ctrl.signal) }
    catch (e) {
      if (ctrl.signal.aborted) return
      const status = (e as {status?: number})?.status
      if (status === 409) setConflict(true)
      if (status === 403 || status === 428) setReadOnly(true)
      setError((status === 409 ? '版本冲突，请刷新版本后核对：' : '') + message(e))
    } finally { operation.current = null; setBusy('') }
  }

  async function write(body: Record<string, unknown>, text: string) {
    if (!state) return
    const next = await dramaApi.changeIdentity(role.id, {
      ...body, request_id: crypto.randomUUID(), expected_revision: state.revision,
    })
    setState(next)
    choose(next, next.receipt?.look_id || look)
    setNotice(text)
    publishIdentity(role.id, next)
  }

  async function propose(file: File, signal: AbortSignal) {
    await inspectSheet(file)
    signal.throwIfAborted()
    setRetryFile(file)
    const asset = await studio.uploadAsset(pid, file, headers(), signal)
    signal.throwIfAborted()
    await write({ action: 'propose', sheet_asset_id: asset.id, layout: 'front_left_right',
      look_id: look || undefined, appearance, costume, style }, '新版本已保存，请检查完整三视图。')
    setRetryFile(undefined)
  }

  async function generate(signal: AbortSignal, resume = false) {
    let id = task
    if (!resume) {
      if (!selected || !size || !ratio) return
      id = await generateSheet(pid, selected, sheetPrompt(source, appearance, costume, style),
        size, ratio, headers()) || ''
      if (!id) return
      setTask(id)
    }
    setBusy('等待生成 · ' + id)
    const file = await generatedFile(pid, id, signal)
    signal.throwIfAborted()
    await propose(file, signal)
    setTask('')
  }

  const ids = { character_id: state?.character_id, look_id: look, look_revision: revision }
  const affected = state ? latestBindings(state, look) : []
  const already = target && state && bindingsAt(state, target).some(b => !b.stale && b.look_id === look && b.look_revision === revision)
  const bound = !!target && !!state && bindingsAt(state, target).length > 0
  const waiting = item?.status === 'REVIEW_REQUIRED' && revision === history.length
  /** 绑定前由工作台确认目标已保存，再以服务端版本提交。 */
  async function bind() {
    if (!target) return
    const saved = prepare ? await prepare(target) : target
    await write({ ...bindCommand(saved), ...ids }, saved.kind === 'canvas' ? '已绑定此节点。' : '已绑定此镜头。')
  }
  /** 解除后不再带入此角色；历史记录保留，可随时重新绑定。 */
  async function unbind() {
    if (target) await write({ ...unbindCommand(target), character_id: state?.character_id }, '已解除绑定，之后的生成不再使用此角色。')
  }
  function leave() {
    if (busy && (!task || !window.confirm('关闭只停止等待，任务可能继续计费。可在生成历史中查找。'))) return
    close()
  }
  return createPortal(<div onClick={e => e.stopPropagation()} onDoubleClick={e => e.stopPropagation()} onPointerDown={e => e.stopPropagation()}
    onKeyDown={e => { if (e.key !== 'Escape') e.stopPropagation() }}>
    <WorkspaceDialog title={'角色定型 · ' + source} kind="identity" onClose={leave}>
      <div className="ci-body" aria-busy={!!busy}>
        <div className="ci-row"><small>项目 #{pid} · 角色 #{role.id}</small>
          <button type="button" disabled={!!busy} onClick={() => refresh(x => x + 1)}>刷新版本</button></div>
        {error && <p role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        {busy && <p role="status">{busy}</p>}
        {!state && !error && <p>正在读取角色…</p>}
        {state && <>
          <p>{identityLabel(state)}</p>
          {(!writable || readOnly) && <p>只读 · 当前没有角色编辑权限，或团队项目缺少编辑租约。</p>}
          <fieldset disabled={!!busy} className="ci-row">
            <label>造型<select value={look} onChange={e => choose(state, e.target.value)}>
              {Object.keys(state.looks || {}).map((id, i) => <option key={id} value={id}>造型 {i + 1} · {id.slice(0, 8)}</option>)}
              <option value="">新造型</option>
            </select></label>
            {!!history.length && <label>版本历史<select value={revision} onChange={e => choose(state, look, Number(e.target.value))}>
              {history.map(r => <option key={r.look_revision} value={r.look_revision}>R{r.look_revision} · {current === r.look_revision ? '当前锁定' : r.status === 'LOCKED' ? '历史锁定' : '待确认'}</option>)}
            </select></label>}
          </fieldset>
          {editable && bound && target && <div className="ci-row"><small>{targetLabel(target)} 正在使用此角色</small>
            <button type="button" disabled={!!busy} onClick={() => run('解除中…', unbind)}>{target.kind === 'canvas' ? '解除此节点绑定' : '解除此镜头绑定'}</button></div>}
          {sheet ? <section>
            <CharacterSheetPreview projectId={pid} sheet={sheet} onReady={onReady} />
            {affected.length > 0 && <div><b>使用此造型的引用</b><ul className="ci-affected">{affected.map(b =>
              <li key={targetLabel(b.target)}>{targetLabel(b.target)} · R{b.look_revision} · {bindingStatus(state, b).text}</li>)}</ul>
              {waiting && !!current && <p>锁定 R{revision} 后，以上 {affected.length} 处仍指向旧版并标记为过期，需返回逐一更新。</p>}</div>}
            {waiting && editable && <div className="ci-row">
              <label><input type="checkbox" disabled={!ready || !!busy} checked={confirmed} onChange={e => confirm(e.target.checked)} /> 我已确认三栏为同一人物、同一造型且全身完整</label>
              <button type="button" className="ci-primary" disabled={!ready || !confirmed || !!busy} onClick={() => run('锁定中…', () => write({ action:'lock', ...ids, confirmed:true, sha256:sheet.sha256 }, '版本已锁定，后续修改将创建新版。'))}>确认锁定</button>
            </div>}
            {editable && target && current === revision && revision === history.length &&
              <button type="button" className="ci-primary" disabled={!ready || !!busy || already} onClick={() => run('绑定中…', bind)}>{already ? '已绑定' : target.kind === 'canvas' ? '绑定到此节点' : '绑定到此镜头'}</button>}
          </section> : <p className="ci-empty">一张横向整图 · 正面 / 左侧 / 右侧<br/>三栏全身完整，不切割。PNG、JPEG 或 WebP，最大 20 MiB。</p>}
          {editable && <fieldset disabled={!!busy}>
            <legend>{look ? '创建新版本 · 保留历史' : '创建造型'}</legend>
            <div className="ci-row">{[['外观', appearance, describe], ['服装', costume, dress], ['画风', style, setStyle]].map(([label, value, set], i) =>
              <label key={i}>{String(label)}<input maxLength={500} value={String(value)} onChange={e => (set as typeof dress)(e.target.value)} /></label>)}</div>
            <label>上传一张完整三视图<input type="file" accept="image/jpeg,image/png,image/webp" onChange={e => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) void run('正在校验并上传…', signal => propose(file, signal))
            }} /></label>
            {retryFile && <button type="button" onClick={() => run('正在重试上传…', signal => propose(retryFile, signal))}>重试保存 {retryFile.name}</button>}
            <div className="ci-row"><label>图片模型<select value={selected?.id || ''} onChange={e => setChoice(e.target.value)}>
              <option value="">请选择模型</option>{models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
            </select></label>
            <button type="button" disabled={!selected || !ratio || !size} onClick={() => run('核对生成费用…', signal => generate(signal))}>{look ? 'AI 重新生成整图' : 'AI 生成整图'}</button></div>
            <small>{catalogError || (!catalog ? '读取模型中…' : !models.length ? '没有已启用的图片模型' : selected && (!ratio || !size) ? '该模型未提供可用横幅规格' : selected ? size + ' · ' + ratio + ' · 单图' : '沿用已有模型设置或手动选择')}</small>
            {task && <button type="button" onClick={() => run('查询原任务…', signal => generate(signal, true))}>查询原任务 {task}</button>}
          </fieldset>}
        </>}
      </div>
    </WorkspaceDialog>
  </div>, host)
}
