import { useEffect, useRef, useState } from 'react'
import LocalFile, { type PickDirectorFile } from './LocalFile'
import { analyzeMvAudio } from '../../api/directorAbsorb'
import { mvAutoShots, type MvAutoShotsResult } from '../../api/directorWorkflow'

/** W4237 MV V2 頂部音樂中樞：主音軌＋四段能量結構條＋三檔剪輯密度＋一鍵按節拍切鏡。
 *  徹底脫離短劇套殼：沒有角色／場景頁籤、沒有腳本文字框，只有音樂與拍點。 */

export type MvDensity = 'slow' | 'normal' | 'fast'

const DENSITIES: { key: MvDensity; label: string }[] = [
  { key: 'slow', label: '慢節奏' },
  { key: 'normal', label: '標準' },
  { key: 'fast', label: '副歌快切' },
]

const SECTION_LABELS: { key: '前奏' | '主歌' | '副歌' | '尾奏'; testId: string }[] = [
  { key: '前奏', testId: 'mv-energy-intro' },
  { key: '主歌', testId: 'mv-energy-verse' },
  { key: '副歌', testId: 'mv-energy-chorus' },
  { key: '尾奏', testId: 'mv-energy-outro' },
]

export default function MvStudioPanel({ url, onUrl, pick, onShots }: {
  url: string
  onUrl: (url: string, name?: string) => void
  pick: PickDirectorFile
  /** 切鏡完成後由頁面把分鏡清單回填成 MV 鏡卡。 */
  onShots: (result: MvAutoShotsResult) => void
}) {
  const [density, setDensity] = useState<MvDensity>('normal')
  const [energy, setEnergy] = useState<{ bpm: number; sections: Record<string, number> } | null>(null)
  const [cut, setCut] = useState<{ busy: boolean; text: string; error: boolean } | null>(null)
  const player = useRef<HTMLAudioElement>(null)
  const energyToken = useRef(0)
  // W4237：主音軌上傳完成（/static/）即自動偵測能量段落，回填四段起點與 BPM。
  useEffect(() => {
    const token = ++energyToken.current
    setEnergy(null)
    if (!url.startsWith('/static/')) return undefined
    let cancelled = false
    analyzeMvAudio(url)
      .then((a) => {
        if (cancelled || token !== energyToken.current) return
        setEnergy({ bpm: a.bpm, sections: Object.fromEntries(Object.entries(a.sections)) })
      })
      .catch(() => { /* 偵測失敗不阻斷：仍可手動切鏡 */ })
    return () => { cancelled = true }
  }, [url])
  const runCut = () => {
    if (!url.startsWith('/static/') || cut?.busy) return
    setCut({ busy: true, text: '切鏡中…', error: false })
    mvAutoShots({ audio_url: url, density })
      .then((result) => {
        onShots(result)
        setCut({ busy: false, text: `已切 ${result.shots.length} 鏡 · BPM ${result.bpm}（${result.bpm_source}）`, error: false })
      })
      .catch((e) => setCut({ busy: false, text: `切鏡失敗：${(e as Error)?.message || '請稍後再試'}`, error: true }))
  }
  return (
    <section className="dc-v3-mode pf-card" data-testid="mv-workbench" aria-label="Music-First 音樂中樞">
      <h2>Music-First · AI MV V2</h2>
      <div className="dc-mv-controls">
        <LocalFile kind="audio" label="上傳歌曲／主音軌" pick={pick} onUrl={onUrl} testId="mv-main-audio" />
        {url.startsWith('blob:') && <p className="dc-note">主音軌僅供本機預覽，上傳成功後才能切鏡與組裝。</p>}
      </div>
      {energy && (
        <div className="dc-mv-energy" data-testid="mv-energy-bar" role="status" aria-label="四段能量結構">
          <span className="dc-mv-bpm">BPM {energy.bpm}</span>
          {SECTION_LABELS.map(({ key, testId }) => energy.sections[key] !== undefined
            ? <span key={key} data-testid={testId}>{key} {energy.sections[key].toFixed(1)}s</span>
            : null)}
        </div>
      )}
      <div className="dc-mv-density" role="radiogroup" aria-label="剪輯密度">
        {DENSITIES.map((d) => (
          <button key={d.key} type="button" role="radio" aria-checked={density === d.key} aria-pressed={density === d.key}
            className={density === d.key ? 'dc-chip is-active' : 'dc-chip'}
            data-testid={`mv-density-${d.key}`} onClick={() => setDensity(d.key)}>{d.label}</button>
        ))}
      </div>
      <button type="button" className="pf-btn pf-btn-lime" data-testid="mv-auto-shots-btn"
        disabled={!url.startsWith('/static/') || cut?.busy} onClick={runCut}>
        {cut?.busy ? '切鏡中…' : '一鍵按節拍切鏡'}
      </button>
      {cut && !cut.busy && <small className={cut.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="mv-cut-note">{cut.text}</small>}
      {url && <audio ref={player} controls src={url} preload="metadata" aria-label="主音軌預覽" />}
    </section>
  )
}