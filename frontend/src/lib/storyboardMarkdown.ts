import type { DirectorShot } from './directorConsole.ts'
import type { DialogueLine } from './directorV5.ts'
import type { ShotScene } from './directorV10.ts'
import type { MediaItem } from './shotMedia.ts'
import { CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES } from './shotGrammar.ts'

type Layers = {
  scene?: ShotScene
  dialogue: readonly DialogueLine[]
  media: readonly MediaItem[]
  prompt?: string
}

function section(label: string, value: string | undefined): string {
  const text = value?.trim() || '未標註'
  return '### ' + label + '\n\n' + text.split(/\r?\n/).map((line) => '    ' + line).join('\n')
}

export function buildStoryboardMarkdown(
  shots: readonly DirectorShot[],
  layersFor: (shot: DirectorShot) => Layers,
): string {
  const sections = shots.filter((shot) => shot.selected).map((shot) => {
    const { scene, dialogue, media, prompt } = layersFor(shot)
    const camera = [
      shot.shotSize && SHOT_SIZES[shot.shotSize],
      shot.cameraAngle && CAMERA_ANGLES[shot.cameraAngle],
      shot.cameraMovement && CAMERA_MOVEMENTS[shot.cameraMovement],
    ].filter(Boolean).join('／')
    return [
      '## 鏡 ' + shot.shot_no + ' · ' + shot.durationSec + ' 秒',
      section('類型', '短劇'),
      section('劇本', shot.narration),
      section('場景', scene?.slot ? '場景 ' + scene.slot + (scene.reverse ? '（含反打角）' : '') : undefined),
      section('畫面與物件', shot.visual),
      section('相機（分鏡設定）', camera),
      section('人物台詞', dialogue.filter(({ text }) => text.trim()).map(({ roleSlot, text }) => '角色 ' + roleSlot + '：' + text).join('\n')),
      section('參考素材', media.map(({ kind, label }) => kind + ' · ' + label).join('\n')),
      section('目前生成提示詞', prompt),
    ].join('\n\n')
  })
  return ['# 短劇分鏡', ...sections].join('\n\n') + '\n'
}
