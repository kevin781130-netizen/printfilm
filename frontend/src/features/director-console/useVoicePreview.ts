import { useEffect, useMemo, useState } from 'react'
import { fetchTtsPreview } from '../../api/directorWorkflow'
import { createVoicePreview, type PreviewState } from '../../lib/voicePreview'

/** 全頁共用一個試聽播放器：同時只播一段，再按同鍵停止。 */
export function useVoicePreview() {
  const [state, setState] = useState<PreviewState>(null)
  const vp = useMemo(() => createVoicePreview({
    fetchAudio: fetchTtsPreview,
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
