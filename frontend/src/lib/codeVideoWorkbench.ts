export type CodeVideoEngine = 'remotion' | 'motion_canvas'
export type ScienceSegment = { title: string; seconds: number; narration: string }

export const EXAMPLE_SEGMENTS: ScienceSegment[] = [
  { title: '什麼是黑洞', seconds: 3, narration: '黑洞的重力強到連光都無法逃出。' },
  { title: '事件視界', seconds: 3, narration: '越過這條界線後，物質與光都無法返回。' },
  { title: '如何觀測', seconds: 3, narration: '我們可以觀測黑洞周圍發亮的氣體。' },
]

export function makeCodeVideoPreview(engine: CodeVideoEngine, topic: string, segments: ScienceSegment[]) {
  const normalized = segments.map(({ title, seconds, narration }) => ({
    title: title.trim(), seconds, narration: narration.trim(),
  }))
  if (!topic.trim() || normalized.length < 1 || normalized.length > 8 ||
      normalized.some(({ title, seconds, narration }) => !title || !narration ||
        !Number.isInteger(seconds) || seconds < 1 || seconds > 15)) return null

  const remotion = engine === 'remotion'
  // Motion Canvas 引擎驗證上限：title ≤ 100、narration ≤ 500，超過就不送出無效 payload
  if (!remotion && normalized.some(({ title, narration }) => title.length > 100 || narration.length > 500)) return null
  const dimensions = remotion ? { fps: 30, width: 1280, height: 720 } : { fps: 24, width: 640, height: 360 }
  const duration_sec = normalized.reduce((sum, segment) => sum + segment.seconds, 0)
  if (duration_sec > 60) return null
  const visuals = ['accretion-disk', 'orbits', 'layers']
  const kinds = ['title', 'bars', 'dot']
  const props_json = remotion ? JSON.stringify({
    script: { topic: topic.trim(), scenes: normalized.map((segment, i) => ({
      id: `scene-${i + 1}`, title: segment.title, narration: segment.narration,
      durationSec: segment.seconds, visual: visuals[i % visuals.length],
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
