import { useEffect, useMemo, useRef, useState } from 'react'
import { fetchTtsPreview } from '../../api/directorWorkflow'
import { createVoicePreview, type PreviewState } from '../../lib/voicePreview'

/** 全頁共用一個試聽播放器：同時只播一段，再按同鍵停止。 */
/** W4179：ttsEngine＝模型頁選定的語音引擎（每次試聽取最新值）。 */
export function useVoicePreview(ttsEngine?: string | null) {
  const [state, setState] = useState<PreviewState>(null)
  const engineRef = useRef(ttsEngine)
  useEffect(() => { engineRef.current = ttsEngine }, [ttsEngine])
  const vp = useMemo(() => createVoicePreview({
    fetchAudio: (text: string, voice: string) => fetchTtsPreview(text, voice, engineRef.current),
    makeAudio: (url) => new Audio(url),
    toUrl: (blob) => URL.createObjectURL(blob),
    revoke: (url) => URL.revokeObjectURL(url),
    speech: typeof window !== 'undefined' && 'speechSynthesis' in window ? window.speechSynthesis : null,
    makeUtterance: (text) => new SpeechSynthesisUtterance(text),
  }, setState), [])
  useEffect(() => () => vp.stop(), [vp])
  return { playing: state?.key ?? null, toggle: vp.toggle }
}

export type VoicePreview = ReturnType<typeof useVoicePreview>
