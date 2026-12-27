import {
  CAMERA_ANGLES,
  CAMERA_MOVEMENTS,
  SHOT_SIZES,
  asCameraAngle,
  asCameraMovement,
  asShotSize,
  type BeatTable,
} from '../../lib/shotGrammar'
import type { DirectorShot } from '../../lib/directorConsole'

type Patch = Partial<Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'beatId'>>

type Props = {
  shot: DirectorShot
  beats: BeatTable
  onChange: (id: string, patch: Patch) => void
}

/** H3-1：單鏡的鏡位三維（大小／角度／運鏡）與節拍選擇；節拍表未建立時誠實提示並停用節拍選擇。 */
export default function ShotGrammarFields({ shot, beats, onChange }: Props) {
  const beatReady = beats.status === 'ready'
  return (
    <div className="dc-shot-grammar" aria-label={`鏡頭 ${shot.shot_no} 鏡位`}>
      <label>
        <span>鏡頭大小</span>
        <select
          value={shot.shotSize ?? ''}
          onChange={(event) => onChange(shot.id, { shotSize: asShotSize(event.target.value) })}
        >
          <option value="">未標註</option>
          {Object.entries(SHOT_SIZES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
      <label>
        <span>機位角度</span>
        <select
          value={shot.cameraAngle ?? ''}
          onChange={(event) => onChange(shot.id, { cameraAngle: asCameraAngle(event.target.value) })}
        >
          <option value="">未標註</option>
          {Object.entries(CAMERA_ANGLES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
      <label>
        <span>運鏡</span>
        <select
          value={shot.cameraMovement ?? ''}
          onChange={(event) => onChange(shot.id, { cameraMovement: asCameraMovement(event.target.value) })}
        >
          <option value="">未標註</option>
          {Object.entries(CAMERA_MOVEMENTS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
      <label>
        <span>所屬節拍</span>
        <select
          value={beatReady && shot.beatId ? shot.beatId : ''}
          disabled={!beatReady}
          title={beatReady ? undefined : '尚未建立節拍表'}
          onChange={(event) => onChange(shot.id, { beatId: event.target.value || undefined })}
        >
          <option value="">{beatReady ? '未綁定' : '尚未建立節拍表'}</option>
          {beatReady && beats.beats.map((beat) => (
            <option key={beat.beat_id} value={beat.beat_id}>{beat.sequence}. {beat.summary}</option>
          ))}
        </select>
      </label>
    </div>
  )
}
