/** 導演台工作流的本地型別與純函式（不依賴網路，先求可離線預覽）。 */
import { cn } from './cn.ts'

/** 四步導演流程：腳本 → 分鏡 → 三視圖 → 鎖臉對嘴成片。 */
export const DIRECTOR_STEPS = [
  { key: 'script', label: '腳本' },
  { key: 'storyboard', label: '分鏡' },
  { key: 'turnaround', label: '三視圖' },
  { key: 'final', label: '成片預覽' },
] as const

export type DirectorStepKey = (typeof DIRECTOR_STEPS)[number]['key']

export interface DirectorShot {
  id: string
  shot_no: number
  narration: string
  visual: string
  durationSec: number
  selected: boolean
}

export interface TurnaroundView {
  key: 'front' | 'side' | 'back'
  label: string
  hint: string
}

/** 後端 A12 角色定稿契約 REQUIRED_VIEWS（character_contract.py:49）= front/side/back。 */
export const TURNAROUND_VIEWS: readonly TurnaroundView[] = [
  { key: 'front', label: '正面', hint: '正面對稱構圖，用於五官錨點' },
  { key: 'side', label: '側面', hint: '側面輪廓，用於髮型與體型' },
  { key: 'back', label: '背面', hint: '背面輪廓，用於髮頂與衣物後背' },
]

/** 依行解析腳本：每行一鏡，「#」開頭為標題列，其餘視為旁白。 */
export function parseDirectorScript(raw: string): DirectorShot[] {
  return raw
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line, index) => ({
      id: `shot-${index + 1}`,
      shot_no: index + 1,
      narration: line.replace(/^#\s*/, ''),
      visual: '',
      durationSec: 5,
      selected: true,
    }))
}

export function selectedShots(shots: DirectorShot[]): DirectorShot[] {
  return shots.filter((shot) => shot.selected)
}

export function totalDuration(shots: DirectorShot[]): number {
  return shots.reduce((sum, shot) => sum + shot.durationSec, 0)
}

export function formatDuration(totalSec: number): string {
  const minutes = Math.floor(totalSec / 60)
  const seconds = totalSec % 60
  return minutes > 0 ? `${minutes}:${String(seconds).padStart(2, '0')}` : `${seconds}s`
}

export function stepIndex(key: DirectorStepKey): number {
  const index = DIRECTOR_STEPS.findIndex((step) => step.key === key)
  return index < 0 ? 0 : index
}

export function canProceed(step: DirectorStepKey, shots: DirectorShot[]): boolean {
  if (step === 'script') return shots.length > 0
  if (step === 'storyboard') return selectedShots(shots).length > 0
  return true
}

/** 把鏡頭陣列序列化回腳本文字（每行一鏡，與 parseDirectorScript 對稱，供後端鏡頭回填編輯器）。 */
export function shotsToScriptText(shots: DirectorShot[]): string {
  return shots.map((shot) => shot.narration).join('\n')
}

export const directorConsoleCardClass = cn('pf-card')