/**
 * W4151 語音試聽：優先 POST /api/director-workflow/tts-preview 取音檔播放；
 * 後端不存在或失敗時降級瀏覽器 speechSynthesis 朗讀，確保點下去一定聽得到。
 */
type AudioLike = { play: () => Promise<void> | void; pause: () => void; onended: ((ev: never) => unknown) | null }
type UtteranceLike = { text: string; lang: string; onend: ((ev: never) => unknown) | null }

export type VoicePreviewDeps<U extends UtteranceLike = UtteranceLike> = {
  fetchAudio: (text: string, voice: string) => Promise<Blob>
  makeAudio: (url: string) => AudioLike
  toUrl: (blob: Blob) => string
  revoke: (url: string) => void
  speech: { speak: (u: U) => void; cancel: () => void } | null
  makeUtterance: (text: string) => U
}

export type PreviewState = { key: string; via: 'backend' | 'speech' } | null

export function createVoicePreview<U extends UtteranceLike>(deps: VoicePreviewDeps<U>, onState: (s: PreviewState) => void) {
  let current: { key: string; stop: () => void } | null = null
  let seq = 0

  const stop = () => {
    if (!current) return
    const c = current
    current = null
    c.stop()
    onState(null)
  }

  const toggle = async (key: string, text: string, voice: string) => {
    const same = current?.key === key
    stop()
    seq += 1
    if (same || !text.trim()) return
    const mine = seq
    const end = (k: string) => () => { if (current?.key === k && seq === mine) { current = null; onState(null) } }
    try {
      const blob = await deps.fetchAudio(text, voice)
      if (mine !== seq) return
      const url = deps.toUrl(blob)
      const audio = deps.makeAudio(url)
      current = { key, stop: () => { audio.pause(); deps.revoke(url) } }
      audio.onended = () => { deps.revoke(url); end(key)() }
      onState({ key, via: 'backend' })
      await audio.play()
    } catch {
      if (mine !== seq || !deps.speech) { if (mine === seq) onState(null); return }
      const u = deps.makeUtterance(text)
      u.lang = 'zh-TW'
      u.onend = end(key)
      const speech = deps.speech
      current = { key, stop: () => speech.cancel() }
      onState({ key, via: 'speech' })
      speech.speak(u)
    }
  }

  return { toggle, stop }
}
