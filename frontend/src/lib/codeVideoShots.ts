// W4371：程式碼影片逐鏡精修——純函式（請求轉換、單鏡草稿驗證、比對哪幾鏡輸出變了）。
import type { CodeVideoVisual, ScienceSegment } from './codeVideoWorkbench'

export type ShotCue = { atSec: number; starts: string[] }
export type ShotCamera = { zoom: [number, number]; pan: [number, number] }
export type ShotScene = { id: string; title: string; narration: string; durationSec: number; visual: CodeVideoVisual; cues?: ShotCue[]; camera?: ShotCamera }
export type PlanShot = ShotScene & { stale: boolean; video_url: string | null }
export type ShotPlan = { ok: true; plan_id: string; topic: string; shots: PlanShot[]; full_url: string | null; audio_url: string | null; rendered?: string[]; skipped?: string[]; cues_changed?: string[]; fitted?: string[] }
export type ShotDraft = { cues?: ShotCue[]; camera?: ShotCamera }

// 與 remotion-science src/schema.mjs 的 OBJECTS 一致
export const SHOT_OBJECTS: Record<CodeVideoVisual, string[]> = {
  'aureole-lamp': ['accent'],
  'prism-light': ['accent'],
  'pulse-grid': ['accent'],
  'accretion-disk': ['photon-ring', 'disk', 'jets'],
  orbits: ['arcs', 'infall', 'particles', 'label', 'lens'],
  layers: ['arcs', 'infall', 'particles', 'label', 'lens'],
}
const LABELS: Record<string, string> = {
  'photon-ring': '光子環', disk: '吸積盤', jets: '噴流', arcs: '光暈弧', infall: '墜落物質', particles: '散射粒子', label: '標籤', lens: '重力透鏡光環',
}
export const objectLabel = (id: string) => LABELS[id] ?? id

export function splitSentences(narration: string): string[] {
  return narration.match(/[^。！？]+[。！？]*/gu) ?? [narration]
}

export function planRequest(topic: string, segments: ScienceSegment[]) {
  return { topic: topic.trim(), segments: segments.map((s) => ({ title: s.title.trim(), seconds: s.seconds, narration: s.narration.trim(), visual: s.visual ?? 'orbits' })) }
}

const inRange = (v: unknown, lo: number, hi: number) => typeof v === 'number' && Number.isFinite(v) && v >= lo && v <= hi

export function validateShotDraft(scene: ShotScene, draft: ShotDraft): { ok: true; patch: ShotDraft; error?: undefined } | { ok: false; error: string } {
  const patch: ShotDraft = {}
  if (draft.cues) {
    let prev = -1
    for (const [i, c] of draft.cues.entries()) {
      if (!inRange(c.atSec, 0, Number.POSITIVE_INFINITY) || c.atSec >= scene.durationSec) return { ok: false, error: `第 ${i + 1} 句時間點要在 0 到鏡頭長度 ${scene.durationSec} 秒之間。` }
      if (c.atSec <= prev) return { ok: false, error: '各句時間點要由小到大。' }
      prev = c.atSec
      const bad = c.starts.find((o) => !SHOT_OBJECTS[scene.visual].includes(o))
      if (bad) return { ok: false, error: `「${objectLabel(bad)}」不屬於這一鏡的畫面。` }
    }
    patch.cues = draft.cues.map((c) => ({ atSec: Math.round(c.atSec * 100) / 100, starts: [...c.starts] }))
  }
  if (draft.camera) {
    const { zoom, pan } = draft.camera
    if (!zoom.every((z) => inRange(z, 1, 2))) return { ok: false, error: '相機推近倍率要在 1 到 2 之間。' }
    if (!pan.every((p) => inRange(p, -200, 200))) return { ok: false, error: '相機平移要在 -200 到 200 之間。' }
    patch.camera = { zoom: [zoom[0], zoom[1]], pan: [pan[0], pan[1]] }
  }
  return { ok: true, patch }
}

export function changedShotIds(before: ReadonlyArray<{ id: string; video_url: string | null }>, after: ReadonlyArray<{ id: string; video_url: string | null }>): string[] {
  const old = new Map(before.map((s) => [s.id, s.video_url]))
  return after.filter((s) => s.video_url !== old.get(s.id)).map((s) => s.id)
}

// W4394：Qwen3 本機配音白名單（與後端 tts_provider.QWEN3_SPEAKERS 一致；service 端另有 4 個不開放）
export const QWEN3_VOICES = ['Vivian', 'Serena', 'Uncle_Fu', 'Dylan', 'Eric'] as const
