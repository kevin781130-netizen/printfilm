import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { WorkspaceDialog } from '../WorkspacePanels'
import { catalogVideoModels, resolveCatalogModelSelection, useMediaModelsCatalog } from '../../../hooks/useMediaModelsCatalog'
import { resolveToolMediaUrl } from '../../../api/tools'
import { ProductionController } from './productionController'
import { productionApi } from './productionClient'
import { deriveStages, failureText, isVideoWrittenBack, shotAssetIssues, type StageInfo, type ProductionShot } from './productionModel'
import './production.css'
import { ProductionIdentity } from '../../character-identity/CharacterIdentityStatus'

/** 產線面板：四階段狀態 + 單鏡影片（派發／狀態／QC／預覽／取消／重試／恢復）。資料一律來自後端持久化結果。 */
export function ProductionPanel({ projectId, canEdit, onClose }: { projectId: number; canEdit: boolean; onClose: () => void }) {
  const controller = useMemo(() => new ProductionController({ api: productionApi }), [])
  const state = useSyncExternalStore(controller.subscribe, controller.getSnapshot)
  const catalog = useMediaModelsCatalog()
  const models = catalogVideoModels(catalog).filter((m) => !('available' in m) || m.available !== false)
  const [modelId, setModelId] = useState('')
  // 每次掛載都（重新）開啟：StrictMode 會模擬卸載後重掛，卸載只作廢在途請求（dispose），重掛必須重新載入
  useEffect(() => { void controller.open(projectId); return () => controller.dispose() }, [controller, projectId])
  useEffect(() => {
    if (modelId && models.some((m) => m.id === modelId)) return
    const next = resolveCatalogModelSelection(catalog, 'video', modelId) || models[0]?.id || ''
    if (next && next !== modelId) setModelId(next)
  }, [catalog, models, modelId])

  const { view, shotId, status } = state
  const shots = view ? Object.values(view.shots).sort((a, b) => a.order - b.order) : []
  const shot = shotId && view ? view.shots[shotId] : null
  const stages = view ? deriveStages(view, shotId, status) : []
  const actions = controller.actions(canEdit, Boolean(modelId))
  const options = { model_id: modelId }
  const failure = failureText(shot, status)

  return <WorkspaceDialog title="影片产线" kind="production" onClose={onClose}>
    <div className="pf-production" data-project-id={projectId}>
      {state.loading && <p className="pf-muted" role="status">正在读取产线状态…</p>}
      {state.error && <p role="alert" className="pf-production-error">{state.error}</p>}
      {state.notice && <p role="status" className="pf-production-notice">{state.notice}</p>}
      {view && !shots.length && <p className="pf-muted">项目还没有分镜。资产确认、分镜与 3D 预演目前由导演 Agent / MCP 工具写入；写入后此处会显示。</p>}
      {view && shots.length > 0 && <>
        <ol className="pf-production-stages" aria-label="四阶段">{stages.map((stage, index) => <StageCard key={stage.key} index={index + 1} stage={stage} />)}</ol>
        <div className="pf-production-body">
          <nav className="pf-production-shots" aria-label="镜头列表">
            {shots.map((item) => <button key={item.shot_id} type="button" aria-pressed={item.shot_id === shotId} onClick={() => void controller.selectShot(item.shot_id)}>
              <b>{item.shot_id}</b><span>{item.title}</span><small>r{item.revision}{item.stale ? ' · 过期' : ''}</small>
            </button>)}
          </nav>
          {shot && <section className="pf-production-detail" aria-label="镜头详情">
            <ShotInfo shot={shot} view={view} />
            <VideoSection shot={shot} />
            <div className="pf-production-controls">
              <label>视频模型<select value={modelId} onChange={(e) => setModelId(e.target.value)} disabled={state.busy}>{models.map((m) => <option key={m.id} value={m.id}>{m.label || m.id}</option>)}</select></label>
              <div className="pf-production-buttons">
                <button type="button" className="pf-primary" disabled={!actions.generate.enabled} title={actions.generate.reason} onClick={() => void controller.generate(options)}>生成视频</button>
                <button type="button" disabled={!actions.cancel.enabled} title={actions.cancel.reason} onClick={() => { if (window.confirm('取消该镜头进行中的视频任务？')) void controller.cancel() }}>取消</button>
                <button type="button" disabled={!actions.retry.enabled} title={actions.retry.reason} onClick={() => void controller.retry(options)}>{actions.retry.mode === 'recover_giveup' ? '恢复' : '重试'}</button>
              </div>
              {[actions.generate, actions.cancel, actions.retry].some((a) => a.reason) && <small className="pf-muted pf-production-reasons">{!actions.generate.enabled && `生成：${actions.generate.reason}　`}{!actions.cancel.enabled && shot.video_task && `取消：${actions.cancel.reason}　`}{!actions.retry.enabled && shot.video_task && `重试：${actions.retry.reason}`}</small>}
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
    </div>
  </WorkspaceDialog>
}

function StageCard({ stage, index }: { stage: StageInfo; index: number }) {
  const names = { assets: '资产确认', storyboard: '分镜', previs: 'Director3D 预演', video: '视频生成' } as const
  return <li className={`pf-stage is-${stage.state.toLowerCase()}`} data-stage={stage.key} data-state={stage.state}>
    <span className="pf-stage-no">{index}</span><b>{names[stage.key]}</b><em>{stage.label}</em><small>{stage.detail}</small>
  </li>
}

function ShotInfo({ shot, view }: { shot: ProductionShot; view: NonNullable<ReturnType<ProductionController['getSnapshot']>['view']> }) {
  const issues = shotAssetIssues(shot, view.assets)
  return <div className="pf-production-shotinfo">
    <h3>{shot.shot_id} · {shot.title}</h3>
    <p>{shot.prompt}</p>
    <ul className="pf-production-assets">{shot.asset_ids.map((id) => {
      const asset = view.assets[id]
      const warn = issues.missing.includes(id) ? '缺少' : issues.unconfirmed.includes(id) ? '待确认' : issues.outdated.includes(id) ? '版本过期' : '已确认'
      return <li key={id}>{asset ? `${asset.name}（${asset.kind}）v${asset.revision}` : id}<em data-warn={warn !== '已确认'}>{warn}</em>{asset && <ProductionIdentity asset={asset} version={view.document_version} />}</li>
    })}</ul>
    {shot.previs && <p className="pf-production-previs"><img alt={`${shot.shot_id} Previs`} src={resolveToolMediaUrl(shot.previs.artifact_url) || shot.previs.artifact_url} /><small>SHA256 {shot.previs.sha256}<br />分镜修订 r{shot.previs.storyboard_revision}{shot.previs.stale ? ` · 已过期：${shot.previs.stale_reason}` : ''}</small></p>}
  </div>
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
