import { AUDIO_MODES, type AudioMode } from '../../lib/directorWorkflow'

type Props = {
  noSubtitles: boolean
  onNoSubtitles: (value: boolean) => void
  audioMode: AudioMode
  onAudioMode: (mode: AudioMode) => void
  musicUrl: string
  onMusicUrl: (value: string) => void
  voiceTrack: string
  onVoiceTrack: (value: string) => void
}

/** 步驟 3：鎖定無字幕、音訊模式、配樂與（預留）配音軌。 */
export default function AudioSubtitlePanel({ noSubtitles, onNoSubtitles, audioMode, onAudioMode, musicUrl, onMusicUrl, voiceTrack, onVoiceTrack }: Props) {
  return (
    <section className="pf-card dc-audio" aria-label="聲音與字幕設定" data-testid="audio-panel">
      <div className="pf-section-head">
        <h2>無字幕與音訊</h2>
        <p>這些設定會跟著每次規劃與組裝一起送出。</p>
      </div>
      <label className="dc-check" data-testid="no-subtitles">
        <input type="checkbox" checked={noSubtitles} onChange={(e) => onNoSubtitles(e.target.checked)} />
        <span>
          <strong>鎖定無字幕</strong>
          <small>禁止畫面自動生成字幕與浮水印（建議保持勾選）</small>
        </span>
      </label>
      <fieldset className="dc-fieldset">
        <legend>音訊模式</legend>
        <div className="dc-choice-grid" role="radiogroup" aria-label="音訊模式">
          {AUDIO_MODES.map((m) => (
            <label key={m.key} className={audioMode === m.key ? 'dc-choice is-active' : 'dc-choice'}>
              <input type="radio" name="dc-audio-mode" value={m.key} checked={audioMode === m.key} onChange={() => onAudioMode(m.key)} data-testid={`audio-${m.key}`} />
              <span><strong>{m.label}</strong><small>{m.hint}</small></span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="dc-field-row">
        <label className="dc-field">
          <span className="dc-field-label">配樂位址（/static/ 開頭）</span>
          <input value={musicUrl} placeholder="/static/generated/…/bgm.wav" onChange={(e) => onMusicUrl(e.target.value)} data-testid="music-url" disabled={audioMode === 'original' || audioMode === 'mute'} />
        </label>
        <label className="dc-field">
          <span className="dc-field-label">配音軌（選填，Qwen3 TTS 預留）</span>
          <input value={voiceTrack} placeholder="/static/…/voice.wav" onChange={(e) => onVoiceTrack(e.target.value)} data-testid="voice-track" />
        </label>
      </div>
      {(audioMode === 'original' || audioMode === 'mute') && (
        <p className="dc-note">「保留原聲」與「靜音」需要後端新版組裝支援；舊版後端會照產出模式混入配樂。</p>
      )}
    </section>
  )
}
