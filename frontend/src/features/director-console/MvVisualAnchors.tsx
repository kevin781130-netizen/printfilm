import LocalFile, { type PickDirectorFile } from './LocalFile'

/** W4237 MV V2 左側極簡 2 格視覺錨點：取代短劇的「角色 1–3／場景 1–3」雙頁籤。
 *  主視覺定調：1 張風格錨點圖，全片自動帶入每鏡圖片列尾端鎖統一色調。
 *  歌手造型：頭肩＋三視圖，僅自動貼入 🎤 歌手對唱鏡（純視覺 B-roll 不硬塞歌手）。 */
export default function MvVisualAnchors({ keyValue, singerUrl, singingCount, pick, onKeyValue, onSingerUrl }: {
  keyValue: string | null
  singerUrl: string | null
  singingCount: number
  pick: PickDirectorFile
  onKeyValue: (url: string, name?: string) => void
  onSingerUrl: (url: string, name?: string) => void
}) {
  return (
    <section className="dc-mv-anchors" data-testid="mv-visual-anchors" aria-label="MV 視覺錨點">
      <div className="dc-mv-anchor" data-testid="mv-anchor-key">
        <h3>主視覺定調</h3>
        {keyValue
          ? <img className="dc-mv-anchor-thumb" src={keyValue} alt="主視覺定調" />
          : <LocalFile kind="image" label="上傳風格錨點圖" pick={pick} onUrl={onKeyValue} testId="mv-key-pick" />}
        <p className="dc-note">1 張風格圖，全片每鏡自動帶入圖片列尾端，鎖統一色調。</p>
      </div>
      <div className="dc-mv-anchor" data-testid="mv-anchor-singer">
        <h3>歌手造型</h3>
        {singerUrl
          ? <img className="dc-mv-anchor-thumb" src={singerUrl} alt="歌手造型" />
          : <LocalFile kind="image" label="上傳頭肩＋三視圖" pick={pick} onUrl={onSingerUrl} testId="mv-singer-pick" />}
        <p className="dc-note">僅自動貼入 🎤 歌手對唱鏡（目前 {singingCount} 鏡）；🎬 視覺空鏡不硬塞歌手。</p>
      </div>
    </section>
  )
}