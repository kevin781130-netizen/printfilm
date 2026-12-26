type Props = {
  burnSubtitles: boolean
  onChange: (burn: boolean) => void
}

/** Step 3 左側：字幕模式開關。預設本層自動上字幕；關閉則輸出無字幕純淨片（clean feed）與時間戳 JSON，交給 CutPilot 做字卡。 */
export default function SubtitleModePanel({ burnSubtitles, onChange }: Props) {
  return (
    <section className="pf-card dc-subtitle" aria-label="字幕模式" data-testid="subtitle-mode" data-burn={burnSubtitles ? 'true' : 'false'}>
      <div className="pf-section-head">
        <h2>字幕模式</h2>
        <p>可隨時切換，不影響其他設定。</p>
      </div>
      <label className="dc-radio">
        <input type="radio" name="dc-subtitle-mode" value="burn" checked={burnSubtitles} onChange={() => onChange(true)} /> 本層自動上字幕（硬燒）
      </label>
      <label className="dc-radio">
        <input type="radio" name="dc-subtitle-mode" value="clean" checked={!burnSubtitles} onChange={() => onChange(false)} /> 輸出無字幕純淨片（clean feed），交給 CutPilot 做字卡
      </label>
      {!burnSubtitles && <p className="dc-hint" role="status">將輸出不含字幕的成片，並附時間戳 JSON 與 cutpilot_handoff.json；本層不再上字幕。</p>}
    </section>
  )
}
