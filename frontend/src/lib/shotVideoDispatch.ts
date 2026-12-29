/**
 * 核准后的分镜视频派发：逐镜提交 → 轮询 → 回填 URL（纯逻辑，依赖全部注入，便于测试）。
 *
 * - 走后端 /api/tools/run（tool=t2v），由后端依所选模型 id 映射 FL2VA manifest；
 *   本模块绝不发送 manifest id、LoRA、参考素材或授权字段（后端也会剥掉用户自带值）。
 * - 逐镜串行：同一时间只有一个在途任务，与「同一 GPU 队列序列化」一致。
 * - 单镜失败不影响其余镜头；超时保留 taskId，可用 resume 续查而不重复提交。
 */
import type { Shot } from '../api'

/** 后端 MANIFEST_BY_MODEL 以小写比对此 id（见 backend fl2va_runtime）。 */
export const H3_VIDEO_MODEL_ID = 'MiniMax-H3'

export type DispatchOptions = { ratio: string; resolution: string; modelId?: string; engine?: string }
export type RunPayload = { toolId: 't2v'; modelId: string; prompt: string; duration: string; ratio: string; resolution: string; engine?: string }
export type EngineRenderRequest = { engine_id: string; input: Record<string, unknown> }
export type EngineRenderResponse = {
  ok: boolean
  code: string | null
  fallback: string | null
  engine_id?: string
  engine_version?: string
  output_contract?: { rendered_path?: string }
}
export type EngineOutcome = 'succeeded' | 'degraded' | 'error'
export type EngineOutcomeSummary = {
  outcome: EngineOutcome
  code: string | null
  fallback: string | null
  renderedPath?: string
  detail?: string
}
export type RunResult = { status: string; urls: string[]; task_id?: string | null }
export type PollResult = { status: string; urls: string[]; error?: string | null }
export type ShotPhase = 'queued' | 'running' | 'succeeded' | 'degraded' | 'failed' | 'timeout' | 'submit_failed' | 'aborted'
export type ShotVideoState = {
  shotId: number
  shotNo: number
  phase: ShotPhase
  taskId?: string
  url?: string
  error?: string
  engineId?: string
  engineOutcome?: EngineOutcome
  code?: string | null
  fallback?: string | null
  renderedPath?: string
}
export type DispatchDeps = {
  run: (payload: RunPayload) => Promise<RunResult>
  poll: (taskId: string) => Promise<PollResult>
  renderEngine?: (payload: EngineRenderRequest) => Promise<EngineRenderResponse>
  sleep: (ms: number) => Promise<void>
  onUpdate?: (state: ShotVideoState) => void
  pollMs?: number
  maxPolls?: number
  signal?: { aborted: boolean }
  /** shot.id → 既有 taskId：直接续查，不重新提交。 */
  resume?: Record<number, string>
}

type ShotLike = Pick<Shot, 'id' | 'shot_no' | 'duration' | 'video_prompt' | 'video_url'>

const TERMINAL_FAIL = new Set(['failed', 'cancelled', 'canceled'])
const MAX_CONSECUTIVE_POLL_ERRORS = 3

/** 待派发镜头：有视频提示词、尚无视频，按 shot_no 升序。 */
export function eligibleShots<T extends ShotLike>(shots: readonly T[]): T[] {
  return shots
    .filter((s) => (s.video_prompt ?? '').trim() !== '' && !s.video_url)
    .sort((a, b) => a.shot_no - b.shot_no)
}

export function buildRunPayload(shot: ShotLike, opts: DispatchOptions): RunPayload {
  const sec = Math.min(30, Math.max(1, Math.round(Number(shot.duration) || 1)))
  return {
    toolId: 't2v', modelId: opts.modelId || H3_VIDEO_MODEL_ID, prompt: shot.video_prompt.trim(),
    duration: `${sec}s`, ratio: opts.ratio, resolution: opts.resolution,
    ...(opts.engine ? { engine: opts.engine } : {}),
  }
}

export function buildEngineRenderPayload(shot: ShotLike, opts: DispatchOptions & { engine: string }): EngineRenderRequest {
  const sec = Math.min(30, Math.max(1, Math.round(Number(shot.duration) || 1)))
  return {
    engine_id: opts.engine.trim(),
    input: {
      shot_id: shot.id,
      shot_no: shot.shot_no,
      prompt: shot.video_prompt.trim(),
      duration_sec: sec,
      ratio: opts.ratio,
      resolution: opts.resolution,
    },
  }
}

export function classifyEngineRenderOutcome(res: EngineRenderResponse | null | undefined): EngineOutcomeSummary {
  if (res && res.ok === true) {
    const renderedPath = typeof res.output_contract?.rendered_path === 'string' && res.output_contract.rendered_path.trim() !== ''
      ? res.output_contract.rendered_path.trim()
      : undefined
    return { outcome: 'succeeded', code: null, fallback: null, renderedPath }
  }
  const code = typeof res?.code === 'string' && res.code.trim() !== '' ? res.code.trim() : 'ENGINE_UNAVAILABLE'
  const fallback = typeof res?.fallback === 'string' && res.fallback.trim() !== '' ? res.fallback.trim() : null
  if (fallback) {
    return { outcome: 'degraded', code, fallback, detail: `${code} (fallback: ${fallback})` }
  }
  return { outcome: 'error', code, fallback: null, detail: code }
}

const errText = (e: unknown) => (e instanceof Error && e.message ? e.message : String(e || '请求失败'))

export async function dispatchShotVideos<T extends ShotLike>(
  shots: readonly T[], opts: DispatchOptions, deps: DispatchDeps,
): Promise<ShotVideoState[]> {
  const pollMs = deps.pollMs ?? 3000
  const maxPolls = deps.maxPolls ?? 200
  const selectedEngine = (opts.engine ?? '').trim()
  const out: ShotVideoState[] = []
  const emit = (s: ShotVideoState) => { deps.onUpdate?.({ ...s }) }

  for (const shot of eligibleShots(shots)) {
    const st: ShotVideoState = { shotId: shot.id, shotNo: shot.shot_no, phase: 'queued', ...(selectedEngine ? { engineId: selectedEngine } : {}) }
    if (deps.signal?.aborted) { st.phase = 'aborted'; out.push(st); emit(st); break }
    out.push(st)

    if (selectedEngine) {
      if (!deps.renderEngine) {
        st.phase = 'failed'; st.engineOutcome = 'error'; st.code = 'ENGINE_UNAVAILABLE'; st.fallback = null
        st.error = 'ENGINE_UNAVAILABLE: 未配置引擎派发接口'
        emit(st)
        continue
      }
      st.phase = 'running'; emit(st)
      try {
        const res = await deps.renderEngine(buildEngineRenderPayload(shot, { ...opts, engine: selectedEngine }))
        const classified = classifyEngineRenderOutcome(res)
        st.engineOutcome = classified.outcome
        st.code = classified.code
        st.fallback = classified.fallback
        if (classified.outcome === 'succeeded') {
          st.phase = 'succeeded'
          if (classified.renderedPath) {
            st.renderedPath = classified.renderedPath
            if (/^(?:\/|https?:\/\/)/.test(classified.renderedPath)) st.url = classified.renderedPath
          }
        } else if (classified.outcome === 'degraded') {
          st.phase = 'degraded'
          st.error = classified.detail
        } else {
          st.phase = 'failed'
          st.error = classified.detail
        }
      } catch (e) {
        st.phase = 'submit_failed'; st.engineOutcome = 'error'; st.code = 'ENGINE_UNAVAILABLE'; st.fallback = null
        st.error = errText(e)
      }
      emit(st)
      if (deps.signal?.aborted) break
      continue
    }

    let taskId = deps.resume?.[shot.id]
    if (!taskId) {
      emit(st)
      try {
        const res = await deps.run(buildRunPayload(shot, opts))
        taskId = res.task_id || undefined
        if (!taskId) throw new Error('NO_TASK_ID: 提交未返回任务编号')
      } catch (e) {
        st.phase = 'submit_failed'; st.error = errText(e); emit(st)
        continue
      }
    }
    st.taskId = taskId
    st.phase = 'running'; emit(st)
    let errors = 0
    let settled = false
    for (let i = 0; i < maxPolls; i++) {
      if (deps.signal?.aborted) { st.phase = 'aborted'; emit(st); settled = true; break }
      let res: PollResult
      try {
        res = await deps.poll(taskId)
        errors = 0
      } catch (e) {
        if (++errors >= MAX_CONSECUTIVE_POLL_ERRORS) { st.phase = 'failed'; st.error = errText(e); emit(st); settled = true; break }
        await deps.sleep(pollMs)
        continue
      }
      if (res.status === 'succeeded') {
        const url = (res.urls || []).find((u) => typeof u === 'string' && u.trim() !== '')
        if (url) { st.phase = 'succeeded'; st.url = url } else { st.phase = 'failed'; st.error = 'EMPTY_RESULT: 任务成功但没有返回视频地址' }
        emit(st); settled = true; break
      }
      if (TERMINAL_FAIL.has(res.status)) { st.phase = 'failed'; st.error = res.error || res.status; emit(st); settled = true; break }
      await deps.sleep(pollMs)
    }
    if (!settled) { st.phase = 'timeout'; emit(st) }
    if (st.phase === 'aborted') break
  }
  return out
}
