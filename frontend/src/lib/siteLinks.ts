/** 站外固定链接（开源仓库等） */

export const GITHUB_REPO_URL = 'https://github.com/yi1108/printfilm'
export const FILM_SKILLS_URL = 'https://www.gitcc.com/ai1/film-skills'
export const CODE_VIDEO_URL = 'https://fog.printfilm.com/'

// Only controls the PRINTFILM launcher. The external renderer owns authorization.
export const CODE_VIDEO_GUEST_ACCESS = true

export function codeVideoHref(signedIn: boolean, guestAccess = CODE_VIDEO_GUEST_ACCESS) {
  if (signedIn) return CODE_VIDEO_URL
  return guestAccess ? '/code-video' : '/auth?next=/'
}
