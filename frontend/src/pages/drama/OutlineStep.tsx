/** 剧情大纲：读取已存设定；仅显式操作允许生成。 */
import { isRequestAborted } from '../../api/http'
import { useEffect, useRef, useState } from 'react'
import {
  dramaApi,
  type DramaProject,
  type DramaScript,
} from '../../api/drama'
import { getImageStyleLabel, type ImageStyleId } from '../../lib/dramaImageStyles'
import {
  autoMissingEpisodeCount,
  getAssetsSeedStatus,
  getEpisodeContentStatus,
  getImageStyleId,
  getSummaryStatus,
  hasSubstantialEpisode,
  parseEpisodeBodies,
} from './dramaWorkspaceUtils'
import { dialog } from '../../lib/dialog'
import Modal from '../../components/ui/Modal'
import { DramaImageStyleModal } from './DramaImageStyleModal'
import { DramaProjectSettingsModal } from './DramaProjectSettingsModal'
import { OutlineEpisodePanel } from './OutlineEpisodePanel'
import { createDramaSettingsService, SUMMARY_GENERATION_ERROR } from '../../features/drama-settings/service'
import { useTeamEditLock } from '../../features/teams/useTeamEditLock'

const settingsService = createDramaSettingsService(dramaApi)

type MetaModalKey = 'source' | 'summary' | 'project'

export type OutlineStepProps = {
  projectId: number
  project: DramaProject
  onProjectChange: (p: DramaProject) => void
  /** 可选：大纲就绪回调（工作区已不再依赖「下一步」） */
  onOutlineReadyChange?: (ready: boolean) => void
  onError: (msg: string) => void
}

// 渲染剧情大纲步骤
export function OutlineStep({
  projectId,
  project,
  onProjectChange,
  onOutlineReadyChange,
  onError,
}: OutlineStepProps) {
  const notifyOutlineReady = (ready: boolean) => onOutlineReadyChange?.(ready)
  const [script, setScript] = useState<DramaScript | null>(project.script || null)
  const [metaModal, setMetaModal] = useState<MetaModalKey | null>(null)
  // 进页即按服务端状态展示，避免摘要/分集生成中外部一片空白
  const [summaryGenerating, setSummaryGenerating] = useState(
    () => getSummaryStatus(project.script || null) === 'generating',
  )
  const [assetsSeeding, setAssetsSeeding] = useState(
    () => getAssetsSeedStatus(project) === 'generating',
  )
  const [episodeGenerating, setEpisodeGenerating] = useState(
    () => getEpisodeContentStatus(project.script || null) === 'generating',
  )
  const [summaryError, setSummaryError] = useState('')
  const [episodeError, setEpisodeError] = useState('')
  const [progress, setProgress] = useState(() => {
    const prog = (project.script?.params || {}).episode_content_progress as
      | { done?: number; total?: number }
      | undefined
    return {
      done: Number(prog?.done) || 0,
      total: Number(prog?.total) || 0,
    }
  })
  const [summaryEditing, setSummaryEditing] = useState(false)
  const [summaryDraft, setSummaryDraft] = useState<Record<string, unknown> | null>(null)
  const [summarySaving, setSummarySaving] = useState(false)
  const [sourceEditing, setSourceEditing] = useState(false)
  const [sourceDraft, setSourceDraft] = useState('')
  const [sourceSaving, setSourceSaving] = useState(false)
  const scriptLock = useTeamEditLock({ projectId, type: 'script', resourceId: 0 }, summaryEditing || sourceEditing, async (isCurrent) => { const fresh = await dramaApi.getScript(projectId); if (isCurrent()) { setScript(fresh); if (summaryEditing) setSummaryDraft(fresh.summary || {}); if (sourceEditing) setSourceDraft(fresh.source || '') } })
  const pipelineRef = useRef(0)
  const [observationRevision, setObservationRevision] = useState(0)

  const summary = (script?.summary || null) as Record<string, unknown> | null
  const summaryStatus = getSummaryStatus(script)
  const episodeStatus = getEpisodeContentStatus(script)
  const assetsSeedStatus = getAssetsSeedStatus(project)
  const episodeCount = Math.max(0, ...[
    summary?.episodeCount, script?.params?.episode_count, project.params?.episode_count,
  ].map(Number).filter(n => Number.isInteger(n) && n <= 120))
  const imageStyleId = getImageStyleId(script, project)

  function openSourceModal() {
    setSourceEditing(false)
    setSourceDraft(script?.source || '')
    setMetaModal('source')
  }

  function openSummaryModal() {
    setSummaryEditing(false)
    setMetaModal('summary')
  }

  function closeMetaModal() {
    setMetaModal(null)
    setSourceEditing(false)
    setSummaryEditing(false)
  }

  // 轮询剧本直到条件满足（worker 异步任务）
  async function pollScriptUntil(
    predicate: (s: DramaScript) => boolean,
    runToken?: number,
  ): Promise<DramaScript | null> {
    const started = Date.now()
    while (Date.now() - started < 45 * 60 * 1000) {
      if (runToken !== undefined && runToken !== pipelineRef.current) return null
      const s = await dramaApi.getScript(projectId)
      setScript(s)
      const prog = (s.params || {}).episode_content_progress as
        | { done?: number; total?: number }
        | undefined
      if (prog && (prog.total || prog.done)) {
        setProgress({
          done: Number(prog.done) || 0,
          total: Number(prog.total) || 0,
        })
      }
      if (predicate(s)) return s
      await new Promise((r) => setTimeout(r, 2000))
    }
    throw new Error('等待生成超时，请刷新后重试')
  }

  // 入队并等待剧本摘要完成
  async function runSummary() {
    const runToken = pipelineRef.current
    setSummaryGenerating(true)
    setSummaryError('')
    try {
      const res = await settingsService.generateSummary(projectId)
      setScript(res.script)
      const finished = await pollScriptUntil((s) => {
        const st = getSummaryStatus(s)
        return st === 'completed' || st === 'failed'
      }, runToken)
      if (!finished) return null
      if (getSummaryStatus(finished) === 'failed') {
        throw new Error(SUMMARY_GENERATION_ERROR)
      }
      const p = await dramaApi.getProject(projectId)
      onProjectChange(p)
      setObservationRevision((value) => value + 1)
      return finished
    } catch (err) {
      if (isRequestAborted(err)) return null
      const msg = SUMMARY_GENERATION_ERROR
      setSummaryError(msg)
      onError(msg)
      return null
    } finally {
      setSummaryGenerating(false)
    }
  }

  // 入队并轮询分集剧本直到完成（摘要任务成功后会自动入队；此处仅兜底）
  async function runEpisodeScripts(runToken?: number, force = false) {
    setEpisodeGenerating(true)
    setEpisodeError('')
    try {
      const current = await dramaApi.getScript(projectId)
      setScript(current)
      const already = getEpisodeContentStatus(current)
      if (already !== 'generating' || force) {
        const res = await dramaApi.episodeScript({
          project_id: projectId,
          batch_size: 1,
          force,
        })
        setScript(res.script)
        setProgress({ done: res.total_generated, total: res.total_target })
      }
      const finished = await pollScriptUntil((s) => {
        const st = getEpisodeContentStatus(s)
        return st === 'completed' || st === 'failed'
      }, runToken)
      if (!finished) return
      if (getEpisodeContentStatus(finished) === 'failed') {
        const msg =
          String((finished.params || {}).episode_content_error || '') ||
          '分集剧本生成失败'
        setEpisodeError(msg)
        onError(msg)
        notifyOutlineReady(false)
        return
      }
      notifyOutlineReady(true)
      const p = await dramaApi.getProject(projectId)
      onProjectChange(p)
    } catch (err) {
      if (isRequestAborted(err)) return
      const msg = err instanceof Error ? err.message : '分集剧本生成失败'
      setEpisodeError(msg)
      onError(msg)
      notifyOutlineReady(false)
    } finally {
      setEpisodeGenerating(false)
    }
  }

  // 手动强制重写全部分集正文
  async function handleRegenerateEpisodes() {
    if (episodeGenerating) return
    const ok = await dialog.confirm({
      title: '重新生成分集剧本',
      message:
        '将清空当前分集正文并按最新剧本摘要重新生成全部集数，已有编辑将丢失。是否继续？',
      confirmText: '重新生成',
      tone: 'danger',
    })
    if (!ok) return
    notifyOutlineReady(false)
    await runEpisodeScripts(undefined, true)
  }

  // Mount only reads existing state. Never resume/retry/dispatch generation here.
  useEffect(() => {
    const token = ++pipelineRef.current
    let timer: ReturnType<typeof setTimeout> | undefined
    const started = Date.now()
    const active = () => token === pipelineRef.current
    async function refresh() {
      try {
        const { script: current, project: fresh } = await settingsService.read(projectId)
        if (!active()) return
        setScript(current)
        onProjectChange(fresh)
        const summaryState = getSummaryStatus(current)
        const episodeState = getEpisodeContentStatus(current)
        const assetState = getAssetsSeedStatus(fresh)
        setSummaryGenerating(summaryState === 'generating')
        setEpisodeGenerating(episodeState === 'generating')
        setAssetsSeeding(assetState === 'generating')
        // Stored provider errors are not settings-load errors or safe UI messages.
        setSummaryError(summaryState === 'failed' ? SUMMARY_GENERATION_ERROR : '')
        setEpisodeError(episodeState === 'failed' ? '分集剧本生成失败，请检查模型配置。' : '')
        const prog = current.params?.episode_content_progress as { done?: number; total?: number } | undefined
        setProgress({ done: Number(prog?.done) || 0, total: Number(prog?.total) || 0 })
        const target = Number(current.summary?.episodeCount || current.params?.episode_count || fresh.params?.episode_count) || 0
        try {
          const bodies = parseEpisodeBodies(current)
          notifyOutlineReady(episodeState !== 'failed' && autoMissingEpisodeCount(bodies, target) === 0 && hasSubstantialEpisode(bodies))
        } catch {
          // The episode panel displays the specific integrity error.
          notifyOutlineReady(false)
        }
        // Observe an already-running job; a terminal state never starts a new one.
        if ([summaryState, episodeState, assetState].includes('generating') && Date.now() - started < 45 * 60 * 1000) {
          timer = setTimeout(() => void refresh(), 2000)
        }
      } catch (err) {
        if (active() && !isRequestAborted(err)) onError('设定读取失败，请重试。')
      }
    }
    void refresh()
    return () => {
      pipelineRef.current += 1
      clearTimeout(timer)
      notifyOutlineReady(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, observationRevision])

  // 更新画面风格
  async function handleStyleChange(styleId: string) {
    try {
      const updated = await settingsService.save(projectId, {
        image_style_id: styleId || undefined,
      })
      setScript(updated)
      const p = await dramaApi.getProject(projectId)
      onProjectChange(p)
    } catch (err) {
      if (isRequestAborted(err)) return
      onError(err instanceof Error ? err.message : '风格更新失败')
    }
  }

  // 进入剧本摘要编辑
  function startSummaryEdit() {
    setSummaryDraft(structuredClone(summary || {}) as Record<string, unknown>)
    setSummaryEditing(true)
  }

  // 保存手动编辑的剧本摘要
  async function saveSummaryEdit() {
    if (!summaryDraft) return
    setSummarySaving(true)
    try {
      const updated = await settingsService.save(projectId, { summary: summaryDraft })
      setScript(updated)
      setSummaryEditing(false)
      setSummaryDraft(null)
      const p = await dramaApi.getProject(projectId)
      onProjectChange(p)
    } catch (err) {
      if (isRequestAborted(err)) return
      onError(err instanceof Error ? err.message : '摘要保存失败')
    } finally {
      setSummarySaving(false)
    }
  }

  const characters = Array.isArray(summary?.characters)
    ? (summary.characters as Array<Record<string, unknown>>)
    : []

  async function saveSourceEdit() {
    setSourceSaving(true)
    try {
      const updated = await settingsService.save(projectId, { source: sourceDraft })
      setScript(updated)
      setSourceEditing(false)
    } catch (err) {
      if (isRequestAborted(err)) return
      onError(err instanceof Error ? err.message : '创意保存失败')
    } finally {
      setSourceSaving(false)
    }
  }

  return (
    <div className="drama-outline-page">
      <div className="drama-outline-toolbar">
        <div className="drama-outline-toolbar-left">
          <DramaImageStyleModal
            variant="field"
            fieldLabel="项目风格"
            title="选择项目风格"
            emptyLabel="未选择"
            value={(imageStyleId as ImageStyleId | '') || ''}
            onChange={(id) => void handleStyleChange(id)}
          />
          <span className="drama-outline-toolbar-meta">
            {episodeCount ? `共 ${episodeCount} 集` : '集数待定'}
            {summaryGenerating || summaryStatus === 'generating'
              ? ' · 全剧摘要生成中…'
              : assetsSeeding || assetsSeedStatus === 'generating'
                ? ' · 抽取资产中…'
                : episodeGenerating || episodeStatus === 'generating'
                  ? progress.total > 0
                    ? ` · 整剧进度 ${progress.done}/${progress.total}`
                    : ' · 分集剧本生成中…'
                  : ''}
          </span>
        </div>
        <div className="drama-outline-toolbar-actions">
          <button
            type="button"
            className={`drama-outline-chip-btn${metaModal === 'source' ? ' is-on' : ''}`}
            onClick={openSourceModal}
          >
            整剧创意
          </button>
          <button
            type="button"
            className={`drama-outline-chip-btn${metaModal === 'project' ? ' is-on' : ''}`}
            onClick={() => setMetaModal('project')}
          >
            项目设置
          </button>
          <button
            type="button"
            className={`drama-outline-chip-btn${metaModal === 'summary' ? ' is-on' : ''}`}
            onClick={openSummaryModal}
          >
            全局设定
          </button>
          {(episodeError || episodeStatus === 'failed') && (
            <button type="button" className="drama-outline-chip-btn" onClick={() => void handleRegenerateEpisodes()}>
              重跑全部分集
            </button>
          )}
        </div>
      </div>

      <Modal
        open={metaModal === 'source'}
        onClose={closeMetaModal}
        title="整剧创意"
        size="lg"
        className="drama-outline-meta-modal"
        footer={
          sourceEditing ? (
            <>
              <button type="button" className="drama-btn-ghost" onClick={() => setSourceEditing(false)}>
                取消编辑
              </button>
              <button
                type="button"
                className="drama-btn-primary"
                disabled={sourceSaving || scriptLock.readOnly}
                onClick={() => void saveSourceEdit()}
              >
                {sourceSaving ? '保存中…' : '保存'}
              </button>
            </>
          ) : (
            <button
              type="button"
              className="drama-btn-ghost"
              onClick={() => {
                setSourceDraft(script?.source || '')
                setSourceEditing(true)
              }}
            >
              编辑
            </button>
          )
        }
      >
        <div className="drama-outline-meta-modal-body">
          {scriptLock.readOnly && <p className="pf-team-alert" role="status">{scriptLock.checking ? '正在取得编辑占用…' : scriptLock.error}<button type="button" onClick={scriptLock.retry}>重新取得编辑权并刷新</button></p>}
        {sourceEditing ? (
            <textarea
              className="drama-ep-section-textarea"
              rows={16}
              value={sourceDraft}
              onChange={(e) => setSourceDraft(e.target.value)}
            />
          ) : (
            <p className="drama-pre">{script?.source?.trim() || '暂无整剧创意'}</p>
          )}
        </div>
      </Modal>

      <Modal
        open={metaModal === 'summary'}
        onClose={closeMetaModal}
        title="全局设定"
        size="lg"
        className="drama-outline-meta-modal"
        footer={
          summaryEditing ? (
            <>
              <button type="button" className="drama-btn-ghost" onClick={() => setSummaryEditing(false)}>
                取消编辑
              </button>
              <button
                type="button"
                className="drama-btn-primary"
                disabled={summarySaving || scriptLock.readOnly}
                onClick={() => void saveSummaryEdit()}
              >
                {summarySaving ? '保存中…' : '保存'}
              </button>
            </>
          ) : (
            <>
              <button type="button" className="drama-btn-ghost" onClick={startSummaryEdit}>
                编辑
              </button>
              <button type="button" className="drama-btn-primary"
                disabled={summaryGenerating || summaryStatus === 'generating'}
                onClick={() => void runSummary()}>
                {summary ? '重新生成' : '生成摘要'}
              </button>
            </>
          )
        }
      >
        <div className="drama-outline-meta-modal-body">
          {scriptLock.readOnly && <p className="pf-team-alert" role="status">{scriptLock.checking ? '正在取得编辑占用…' : scriptLock.error}<button type="button" onClick={scriptLock.retry}>重新取得编辑权并刷新</button></p>}
          {summaryGenerating || summaryStatus === 'generating' ? (
            <p className="drama-loader">全剧摘要生成中…</p>
          ) : null}
          {summaryError || summaryStatus === 'failed' ? (
            <p className="drama-error">{summaryError || '摘要生成失败'}</p>
          ) : null}
          {summaryEditing && summaryDraft ? (
            <div className="drama-outline-edit">
              <EditableSummaryField
                label="剧名"
                value={String(summaryDraft.seriesTitle || '')}
                onChange={(v) =>
                  setSummaryDraft((prev) => (prev ? { ...prev, seriesTitle: v } : prev))
                }
              />
              <EditableSummaryField
                label="自定义集数"
                value={String(summaryDraft.episodeCount ?? '')}
                onChange={(v) =>
                  setSummaryDraft((prev) =>
                    prev ? { ...prev, episodeCount: v ? Number(v) || v : '' } : prev,
                  )
                }
              />
              <EditableSummaryField
                label="故事类型"
                value={String(summaryDraft.storyType || '')}
                onChange={(v) => setSummaryDraft((prev) => (prev ? { ...prev, storyType: v } : prev))}
              />
              <EditableSummaryField
                label="一句话故事"
                value={String(summaryDraft.oneLineStory || '')}
                onChange={(v) =>
                  setSummaryDraft((prev) => (prev ? { ...prev, oneLineStory: v } : prev))
                }
                multiline
              />
              <EditableSummaryField
                label="故事梗概"
                value={String(summaryDraft.synopsis || '')}
                onChange={(v) => setSummaryDraft((prev) => (prev ? { ...prev, synopsis: v } : prev))}
                multiline
              />
            </div>
          ) : null}
          {!summaryEditing && summary ? (
            <div className="drama-summary-structured">
              <SummaryField label="剧名" value={String(summary.seriesTitle || '')} />
              <SummaryField label="故事类型" value={String(summary.storyType || '')} />
              <SummaryField label="一句话故事" value={String(summary.oneLineStory || '')} />
              <SummaryField label="故事梗概" value={String(summary.synopsis || '')} />
              {characters.length > 0 ? (
                <section>
                  <h4>人物</h4>
                  <p className="drama-muted">
                    {characters.map((ch) => String(ch.name || '')).filter(Boolean).join('、')}
                  </p>
                </section>
              ) : null}
            </div>
          ) : null}
          {!summaryEditing && !summary && summaryStatus !== 'generating' && !summaryError ? (
            <p className="drama-muted">暂无全局设定，可手动编辑保存或点击生成摘要。</p>
          ) : null}
        </div>
      </Modal>

      <DramaProjectSettingsModal
        open={metaModal === 'project'}
        projectId={projectId}
        project={project}
        script={script}
        onClose={closeMetaModal}
        onProjectChange={onProjectChange}
        onScriptChange={setScript}
        onError={onError}
      />

      {/* 外部整剧进度：摘要 → 资产 → 分集，主界面可见 */}
      {summaryGenerating ||
      summaryStatus === 'generating' ||
      assetsSeeding ||
      assetsSeedStatus === 'generating' ||
      episodeGenerating ||
      episodeStatus === 'generating' ? (
        <div className="drama-outline-pipeline" role="status" aria-live="polite">
          <div className="drama-outline-pipeline-main">
            <span className="drama-outline-pipeline-pulse" aria-hidden />
            <div>
              <strong>
                {summaryGenerating || summaryStatus === 'generating'
                  ? '全剧摘要生成中…'
                  : assetsSeeding || assetsSeedStatus === 'generating'
                    ? '抽取资产中…'
                    : progress.total > 0
                      ? `分集剧本生成中 · 整剧进度 ${progress.done}/${progress.total}`
                      : '分集剧本生成中…'}
              </strong>
              <p>
                {summaryGenerating || summaryStatus === 'generating'
                  ? '顺序：整剧摘要 → 抽取资产 → 分集剧本 → 每集立刻 AI 分镜'
                  : assetsSeeding || assetsSeedStatus === 'generating'
                    ? '正在从整剧摘要抽取角色/场景到资产库，完成后开始生成各集剧本'
                    : '每集剧本完成后立即执行 AI 分镜；左侧可看「AI 分镜中…」状态'}
              </p>
            </div>
          </div>
          {!(summaryGenerating || summaryStatus === 'generating') &&
          !(assetsSeeding || assetsSeedStatus === 'generating') &&
          progress.total > 0 ? (
            <div className="drama-outline-pipeline-bar" aria-hidden>
              <div
                className="drama-outline-pipeline-bar-fill"
                style={{
                  width: `${Math.min(100, Math.round((100 * progress.done) / progress.total))}%`,
                }}
              />
            </div>
          ) : (
            <div className="drama-outline-pipeline-bar is-indeterminate" aria-hidden>
              <div className="drama-outline-pipeline-bar-fill" />
            </div>
          )}
        </div>
      ) : null}

      <OutlineEpisodePanel
        projectId={projectId}
        script={script}
        episodeCount={episodeCount}
        summaryReady={Boolean(summary)}
        summaryGenerating={summaryGenerating || summaryStatus === 'generating'}
        assetsSeeding={assetsSeeding || assetsSeedStatus === 'generating'}
        episodeGenerating={episodeGenerating || episodeStatus === 'generating'}
        episodeProgress={progress}
        imageStyleLabel={getImageStyleLabel(imageStyleId) || undefined}
        storyType={String(summary?.storyType || '') || undefined}
        onScriptChange={setScript}
        onProjectChange={onProjectChange}
        onOpenEpisodes={() => undefined}
      />
    </div>
  )
}

function SummaryField({ label, value }: { label: string; value: string }) {
  if (!value) return null
  return (
    <section className="drama-summary-field">
      <h4>{label}</h4>
      <p className="drama-pre">{value}</p>
    </section>
  )
}

function EditableSummaryField({
  label,
  value,
  onChange,
  multiline = false,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  multiline?: boolean
}) {
  return (
    <label className="drama-outline-edit-field">
      <span>{label}</span>
      {multiline ? (
        <textarea rows={3} value={value} onChange={(e) => onChange(e.target.value)} />
      ) : (
        <input type="text" value={value} onChange={(e) => onChange(e.target.value)} />
      )}
    </label>
  )
}
