/** 本機單人自用模式：僅前端開關，不碰後端。
 *
 * 預設開啟（VITE_LOCAL_SOLO_MODE !== 'false'）。開啟後前端視本機擁有者已登入：
 * - 不再導向 /auth 密碼登入頁，也不顯示登入表單與登出按鈕；
 * - 造訪 /login 亦直接導向 /drama/projects/1 工作區；
 * - API 請求攜帶本機 token，不會因 localStorage 缺少 token 而在前端攔截報錯。
 *
 * 僅供本機單人自用，不修改任何後端邏輯。
 */

export const LOCAL_SOLO_TOKEN = 'local-solo-owner'

export function isLocalSoloMode(): boolean {
  return import.meta.env.VITE_LOCAL_SOLO_MODE !== 'false'
}

export function localSoloUser(): { id: number; email: string; nickname: string; quota_left: number } {
  return {
    id: 1,
    email: 'local@printfilm.solo',
    nickname: '本機擁有者',
    quota_left: 0, // 本機單人模式不做配額顯示；欄位僅為滿足 User 型別
  }
}
