import type { BlockingStage } from '../api/blocking'
import type { BlockingSpec } from './blockingSpec'

type Key = { frame: number; position: number[] }
type Stage = BlockingStage & { scene_id?: string }

export function liveWhiteboxUrl(spec: BlockingSpec, stage: Stage, shotNo: number): string {
  const camera = spec.camera as { path: Key[] } | undefined
  const characters = spec.characters as { id: string; path: Key[] }[]
  const props = (spec.props ?? []) as { name: string; scene_id?: string }[]
  const range = (path: Key[]) => path.filter(({ frame }) => frame >= stage.start_frame && frame <= stage.end_frame)
  const cameraKeys = range(camera?.path ?? [])
  if (!cameraKeys.length || !Array.isArray(characters) || stage.characters.length > 2) {
    throw new Error('小工具目前支援有機位及最多兩名角色的分鏡')
  }
  const orbit = ({ position: [x, y, height] }: Key) => {
    // Blender 的地面 Y 轉成小工具的 -Z。相機固定看向小工具的 TARGET。
    const z = -y + 0.5
    const up = height - 0.9
    const horizontal = Math.hypot(x, z)
    return {
      az: (Math.atan2(x, z) * 180 / Math.PI + 360) % 360,
      el: Math.atan2(up, horizontal) * 180 / Math.PI,
      dist: Math.hypot(horizontal, up),
    }
  }
  const position = ({ position: [x, y] }: Key) => [x, -y]
  const chars = stage.characters.map((id) => {
    const keys = range(characters.find((character) => character.id === id)?.path ?? [])
    if (!keys.length) throw new Error('此鏡缺少角色走位')
    return { start: position(keys[0]), end: position(keys[keys.length - 1]) }
  })
  const names = props.filter((prop) => !prop.scene_id || prop.scene_id === stage.scene_id).map(({ name }) => name)
  // Slice 2：小工具讀 ?load 預載端點，並輸出 wbox_shot<N>_<timestamp>.mp4，N 使用 shotNo。
  const load = {
    shot: stage.shot_id,
    shotNo,
    cam: { start: orbit(cameraKeys[0]), end: orbit(cameraKeys[cameraKeys.length - 1]) },
    chars,
    props: {
      chairs: names.filter((name) => /chair|椅/i.test(name)).length,
      tables: names.filter((name) => /table|桌/i.test(name)).length,
      extra: names.some((name) => !/chair|椅|table|桌|^wall_|^floor$/i.test(name)),
    },
  }
  return 'http://localhost:5173/?load=' + encodeURIComponent(JSON.stringify(load))
}
