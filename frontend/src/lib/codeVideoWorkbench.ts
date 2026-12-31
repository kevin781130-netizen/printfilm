export type CodeVideoEngine = 'remotion' | 'motion_canvas'
export type CodeVideoVisual = 'accretion-disk' | 'orbits' | 'layers' | 'aureole-lamp' | 'prism-light' | 'pulse-grid'
export type ScienceSegment = { title: string; seconds: number; narration: string; visual?: CodeVideoVisual }

export const EXAMPLE_SEGMENTS: ScienceSegment[] = [
  { title: '什麼是黑洞', seconds: 3, narration: '黑洞的重力強到連光都無法逃出。' },
  { title: '事件視界', seconds: 3, narration: '越過這條界線後，物質與光都無法返回。' },
  { title: '如何觀測', seconds: 3, narration: '我們可以觀測黑洞周圍發亮的氣體。' },
]

// W4291：向導演台看齊——引擎規格與 CutPilot handoff 契約共用同一組常數。
const REMOTION_SPEC = { fps: 30, width: 1280, height: 720 }
const MOTION_SPEC = { fps: 24, width: 640, height: 360 }
const TICKS_PER_SECOND = 120000
const VISUALS: readonly CodeVideoVisual[] = ['accretion-disk', 'orbits', 'layers', 'aureole-lamp', 'prism-light', 'pulse-grid']

export function makeCodeVideoPreview(engine: CodeVideoEngine, topic: string, segments: ScienceSegment[]) {
  const normalized = segments.map(({ title, seconds, narration, visual }) => ({
    title: title.trim(), seconds, narration: narration.trim(),
    ...(visual ? { visual } : {}),
  }))
  if (!topic.trim() || normalized.length < 1 || normalized.length > 8 ||
      normalized.some(({ title, seconds, narration }) => !title || !narration ||
        !Number.isInteger(seconds) || seconds < 1 || seconds > 15)) return null

  const remotion = engine === 'remotion'
  if (!remotion && normalized.some(({ visual }) => visual)) return null
  // Motion Canvas 引擎驗證上限：title ≤ 100、narration ≤ 500，超過就不送出無效 payload
  if (!remotion && normalized.some(({ title, narration }) => title.length > 100 || narration.length > 500)) return null
  const dimensions = remotion ? REMOTION_SPEC : MOTION_SPEC
  const duration_sec = normalized.reduce((sum, segment) => sum + segment.seconds, 0)
  if (duration_sec > 60) return null
  const visuals = [...VISUALS]
  const kinds = ['title', 'bars', 'dot']
  const props_json = remotion ? JSON.stringify({
    script: { topic: topic.trim(), scenes: normalized.map((segment, i) => ({
      id: `scene-${i + 1}`, title: segment.title, narration: segment.narration,
      durationSec: segment.seconds,
      // W4291：段落可自選視覺；未指定或非法值維持原有循環默认。
      visual: VISUALS.includes(segment.visual as CodeVideoVisual) ? segment.visual : visuals[i % visuals.length],
    })) },
  }) : {
    ...dimensions,
    shots: normalized.map(({ title, seconds, narration }, i) => ({
      id: `scene-${i + 1}`, title, narration, duration_s: seconds, kind: kinds[i % kinds.length],
    })),
  }
  return {
    topic: topic.trim(), segments: normalized, duration: duration_sec, dimensions,
    payload: { engine_id: engine, input: { scene_id: remotion ? 'ScienceExplainer' : 'ScienceMontage',
      props_json, duration_sec, ...dimensions } },
  }
}

export function canRenderCodeVideo(preview: object | null, confirmed: object | null, busy: boolean) {
  return !!preview && confirmed === preview && !busy
}

/** W4291：每段在成片中的起訖秒（連續覆蓋，無縫接）。 */
export function segmentStarts(segments: ReadonlyArray<{ seconds: number }>): number[] {
  let cursor = 0
  return segments.map((segment) => { const start = cursor; cursor += segment.seconds; return start })
}

/** W4291：段落上移／下移（邊界不動）；回新陣列。 */
export function moveSegment<T>(segments: readonly T[], index: number, direction: number): T[] {
  const target = index + direction
  if (target < 0 || target >= segments.length || target === index) return [...segments]
  const next = [...segments]
  const [moved] = next.splice(index, 1)
  next.splice(target, 0, moved)
  return next
}

/** W4291：秒轉 m:ss（時間碼顯示）。 */
export function formatTimecode(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds))
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`
}

export type CodeVideoHandoffInput = {
  topic: string
  engineId: CodeVideoEngine
  segments: ReadonlyArray<{ title: string; seconds: number; narration: string }>
  sha256: string
  masterName?: string
  sequenceId?: string
}

/**
 * W4291：把已渲染的程式動畫成片包成 CutPilot 母帶交接契約（handoff.py schema_version 1）。
 * 時間軸 120000 ticks/秒；shots 逐段連續覆蓋且對齊幀格；dialogue 每段旁白一cue（timing_source=manual）。
 * SHA-256 由呼叫端對成片位元組计算後带入。
 */
export function buildCodeVideoHandoff(input: CodeVideoHandoffInput) {
  const spec = input.engineId === 'remotion' ? REMOTION_SPEC : MOTION_SPEC
  const fpsNum = spec.fps
  const fpsDen = 1
  const ticksPerFrame = TICKS_PER_SECOND / fpsNum
  const durationSec = input.segments.reduce((sum, segment) => sum + segment.seconds, 0)
  const frameCount = durationSec * fpsNum
  const durationTicks = frameCount * ticksPerFrame
  let cursor = 0
  const shots = input.segments.map((segment, i) => {
    const start = cursor
    cursor += segment.seconds
    return { shot_id: `scene-${i + 1}`, start_tick: start * TICKS_PER_SECOND, end_tick: cursor * TICKS_PER_SECOND }
  })
  const dialogue = input.segments.map((segment, i) => ({
    cue_id: `cue-${i + 1}`,
    shot_id: `scene-${i + 1}`,
    start_tick: shots[i].start_tick,
    end_tick: shots[i].end_tick,
    text: segment.narration,
    lang: 'zh',
    speaker_id: 'narrator',
    timing_source: 'manual',
  }))
  return {
    schema_version: 1,
    project_id: 'code-video',
    sequence_id: input.sequenceId ?? `seq-${Date.now()}`,
    source_revision: '1',
    model_metadata: { engine: input.engineId, topic: input.topic.trim() },
    title: input.topic.trim(),
    source: {
      path: input.masterName ?? 'master.mp4',
      fps_num: fpsNum,
      fps_den: fpsDen,
      frame_count: frameCount,
      duration_ticks: durationTicks,
      width: spec.width,
      height: spec.height,
      caption_state: 'clean',
      sha256: input.sha256,
    },
    shots,
    dialogue,
  }
}