/**
 * 生产前确认：剧本指纹 + localStorage 核准纪录（纯前端，不改后端 API）。
 *
 * - 指纹只取「用户可编辑的剧本内容」（项目级提示词 + 各镜脚本字段），不含生成产物
 *   （image_url / video_url / status / version），所以生成进度不会让核准失效，编辑剧本才会。
 * - 核准 key 同时包含 project id 与指纹：编辑任何剧本字段 → 指纹改变 → 旧 key 查不到 → 自动失效。
 */
import type { Project, Shot } from '../api'

export type ApprovalRecord = { projectId: number; hash: string; approvedAt: string }
export type ApprovalStorage = Pick<Storage, 'getItem' | 'setItem'>
export type ScriptSource = Pick<Project, 'id' | 'source_text'> &
  Partial<Pick<Project, 'character_bible' | 'style_prompt' | 'character_prompt' | 'extra_prompt'>> & {
    shots: ReadonlyArray<Partial<Shot> & Pick<Shot, 'shot_no'>>
  }
export type OverviewRow = {
  key: number
  shotNo: number
  imageUrl: string | null
  version: number
  placeholder: boolean
  narration: string
  duration: number
  status: string
}

const PROJECT_FIELDS = ['source_text', 'character_bible', 'style_prompt', 'character_prompt', 'extra_prompt'] as const
const SHOT_FIELDS = [
  'shot_no', 'duration', 'narration', 'overlay_title', 'overlay_subtitle',
  'img_prompt', 'video_prompt', 'segment_script', 'camera', 'bgm_mood',
] as const
const KEY_PREFIX = 'filmprint.previewApproval.v1'

function fnv1a32(text: string, seed: number): string {
  let h = seed >>> 0
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h.toString(16).padStart(8, '0')
}

/** 剧本内容指纹（16 位 hex，两路 FNV-1a 32）。镜头按 shot_no 排序，与数组顺序无关。 */
export function scriptFingerprint(project: ScriptSource): string {
  const proj = PROJECT_FIELDS.map((k) => project[k] ?? '')
  const shots = [...project.shots]
    .sort((a, b) => a.shot_no - b.shot_no)
    .map((s) => SHOT_FIELDS.map((k) => s[k] ?? ''))
  const canonical = JSON.stringify([proj, shots])
  return fnv1a32(canonical, 0x811c9dc5) + fnv1a32(canonical, 0x050c5d1f)
}

export function approvalKey(projectId: number, hash: string): string {
  return `${KEY_PREFIX}.${projectId}.${hash}`
}

export function approveScript(storage: ApprovalStorage, project: ScriptSource, now: Date = new Date()): ApprovalRecord {
  const hash = scriptFingerprint(project)
  const record: ApprovalRecord = { projectId: project.id, hash, approvedAt: now.toISOString() }
  storage.setItem(approvalKey(project.id, hash), JSON.stringify(record))
  return record
}

/** 当前剧本的有效核准纪录；没有、损坏、或内容与当前指纹 / 项目不符都回 null。 */
export function readApproval(storage: ApprovalStorage | null | undefined, project: ScriptSource): ApprovalRecord | null {
  if (!storage) return null
  const hash = scriptFingerprint(project)
  let raw: string | null
  try {
    raw = storage.getItem(approvalKey(project.id, hash))
  } catch {
    return null
  }
  if (!raw) return null
  try {
    const rec = JSON.parse(raw) as Partial<ApprovalRecord>
    if (rec.projectId !== project.id || rec.hash !== hash || typeof rec.approvedAt !== 'string') return null
    return { projectId: rec.projectId, hash: rec.hash, approvedAt: rec.approvedAt }
  } catch {
    return null
  }
}

/** 生成 CTA 闸门：仅在「待确认分镜」阶段且尚未核准时阻挡。 */
export function generateGate(input: { needsScriptConfirm: boolean; approved: boolean }): {
  blocked: boolean
  reason: 'pending' | null
} {
  return input.needsScriptConfirm && !input.approved ? { blocked: true, reason: 'pending' } : { blocked: false, reason: null }
}

/** 全部镜头总览数据：按 shot_no 排序，缺图标记 placeholder。 */
export function shotOverviewRows(shots: ReadonlyArray<Shot>): OverviewRow[] {
  return [...shots]
    .sort((a, b) => a.shot_no - b.shot_no)
    .map((s) => ({
      key: s.id,
      shotNo: s.shot_no,
      imageUrl: s.image_url || null,
      version: s.version,
      placeholder: !s.image_url,
      narration: s.narration,
      duration: s.duration,
      status: s.status,
    }))
}

export function browserApprovalStorage(): ApprovalStorage | null {
  try {
    return typeof window !== 'undefined' && window.localStorage ? window.localStorage : null
  } catch {
    return null
  }
}
