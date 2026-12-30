/** W4181：導演台主入口——記住最後使用的專案，/director 直接導向它（沒有就用預設專案）。 */
export const DIRECTOR_LAST_PROJECT_KEY = 'pf_last_director_project_id'
export const DEFAULT_DIRECTOR_PROJECT_ID = 36

type ReadStorage = Pick<Storage, 'getItem'>
type WriteStorage = Pick<Storage, 'setItem'>

const asProjectId = (raw: unknown): number | null => {
  const text = typeof raw === 'string' ? raw.trim() : ''
  return /^[1-9]\d{0,9}$/.test(text) ? Number(text) : null
}

/** 讀最後使用的專案 id；缺少、非正整數或儲存體拒絕存取一律回預設。 */
export function readLastDirectorProjectId(storage: ReadStorage | undefined | null): number {
  try { return asProjectId(storage?.getItem(DIRECTOR_LAST_PROJECT_KEY)) ?? DEFAULT_DIRECTOR_PROJECT_ID } catch { return DEFAULT_DIRECTOR_PROJECT_ID }
}

/** 記下目前專案（只收正整數；儲存體不可用時安靜略過）。 */
export function rememberDirectorProjectId(storage: WriteStorage | undefined | null, raw: unknown): void {
  const id = asProjectId(raw)
  if (id == null) return
  try { storage?.setItem(DIRECTOR_LAST_PROJECT_KEY, String(id)) } catch { /* 無法儲存就維持預設 */ }
}

/** 導向目標：整段 query（如 ?view=mv、?view=models）原樣保留。 */
export function directorEntryTarget(projectId: number, search: string): string {
  return `/drama/projects/${projectId}/director-console${search}`
}
