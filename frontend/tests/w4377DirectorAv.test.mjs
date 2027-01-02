import assert from 'node:assert/strict'
import { test } from 'node:test'
import { formatH3ShotPrompt } from '../src/lib/directorV5.ts'
import { stripShotTitle, presentCastSlots, mediaForSend, defaultShotSeconds, wavSeconds, applyDialogueDurations } from '../src/lib/directorAvSync.ts'

const head1 = '/static/p3/role1_head.png', sheet1 = '/static/p3/role1_sheet.png'
const head2 = '/static/p3/role2_head.png', sheet2 = '/static/p3/role2_sheet.png'
const scene1 = '/static/p3/scene1_main.png'
const cast = [{ slot: 1, name: '阿明', urls: [head1, sheet1] }, { slot: 2, name: '老顧客', urls: [head2, sheet2] }]
const auto = (url, i) => ({ id: `auto-${i}`, kind: 'image', url, origin: 'character_auto', label: `角色圖 ${i}` })
const allChars = [head1, sheet1, head2, sheet2].map(auto)
const sceneItem = { id: 'scene-1-main', kind: 'image', url: scene1, origin: 'scene_auto', label: '場景 1 便利商店內部・冷調夜景' }
const scenes = [{ slot: 1, name: '便利商店內部', lighting: '冷調夜景', main: scene1, reverse: '' }]

test('② prompt drops the quoted dialogue text and the storyboard title (shot 6 burn-in)', () => {
  const p = formatH3ShotPrompt({
    shotNo: 6, narration: '她已經知道：阿明從收銀台後方走出，朝著架位走去', media: [...allChars, sceneItem],
    cast: [{ slot: 1, name: '角色 1', urls: [head1, sheet1] }, { slot: 2, name: '角色 2', urls: [head2, sheet2] }],
    dialogues: [{ roleSlot: 1, text: '妳認識我？', emotion: '驚訝' }, { roleSlot: 2, text: '認識。', emotion: '平靜' }],
  })
  assert.doesNotMatch(p, /認識/)
  assert.doesNotMatch(p, /她已經知道/)
  assert.doesNotMatch(p, /「[^」]*」/, 'no 「」-quoted text anywhere in the engine prompt')
  assert.match(p, /\[Shot 6\] 阿明從收銀台後方走出/)
  // c2cc8037：沒有音訊參考時不寫對嘴指令（避免引擎把控制句當台詞念）。
  assert.doesNotMatch(p, /Lip sync|Keep all other mouths closed/)
})

test('② with an audio reference the English lip-sync control appears once and carries no dialogue text', () => {
  const audio = { id: 'a1', kind: 'audio', url: '/static/a1.wav', origin: 'manual', source: 'manual', label: '角色1台詞', dialogueSlot: 1 }
  const p = formatH3ShotPrompt({
    shotNo: 6, narration: '阿明從收銀台後方走出', media: [...allChars, sceneItem, audio],
    cast: [{ slot: 1, name: '角色 1', urls: [head1, sheet1] }, { slot: 2, name: '角色 2', urls: [head2, sheet2] }],
    dialogues: [{ roleSlot: 1, text: '妳認識我？', emotion: '驚訝' }],
  })
  assert.equal((p.match(/Lip sync:/g) ?? []).length, 1)
  assert.match(p, /Lip sync: character 1 in <Picture 1> to <Audio 1> only\. Delivery: surprised\. Keep all other mouths closed\./)
  assert.doesNotMatch(p, /認識/)
  assert.doesNotMatch(p, /[\u3000-\u9fff]{2,}[^\n]*Lip sync|Lip sync[^\n]*[\u3000-\u9fff]/)
})

test('② stripShotTitle keeps speaker-like prefixes that are cast names', () => {
  assert.equal(stripShotTitle('細銀戒指：便利商店收銀台後方', ['阿明']), '便利商店收銀台後方')
  assert.equal(stripShotTitle('阿明：低頭看戒指', ['阿明']), '阿明：低頭看戒指')
  assert.equal(stripShotTitle('沒有標題的一句話，後面：才有冒號', []), '沒有標題的一句話，後面：才有冒號')
})

test('③ only characters that appear get their refs; empty shot gets none', () => {
  assert.deepEqual(presentCastSlots({ narration: '白色折紙鶴特寫，放在貨架邊緣' }, cast, []), [])
  assert.deepEqual(presentCastSlots({ narration: '老婦人臉部特寫' }, cast, [{ roleSlot: 2, text: '紙鶴，妳收到了。' }]), [2])
  assert.deepEqual(presentCastSlots({ narration: '阿明看向時鐘' }, cast, []), [1])
  assert.deepEqual(presentCastSlots({ narration: '一位女人走進店裡' }, cast, []), [1, 2], 'person hinted but unnamed: keep all (old behaviour)')
})

test('③ mediaForSend strips absent characters and guarantees the assigned scene image', () => {
  const crane = mediaForSend([...allChars], { narration: '白色折紙鶴特寫' }, { cast, dialogues: [], scenes, shotScene: { slot: 1, reverse: false } })
  assert.deepEqual(crane.filter((m) => m.origin === 'character_auto'), [])
  assert.ok(crane.some((m) => m.url === scene1), 'assigned scene must be sent')
  const lady = mediaForSend([...allChars, sceneItem], { narration: '老婦人臉部特寫' }, { cast, dialogues: [{ roleSlot: 2, text: 'x' }], scenes, shotScene: { slot: 1, reverse: false } })
  assert.deepEqual(lady.filter((m) => m.origin === 'character_auto').map((m) => m.url), [head2, sheet2])
  const manual = { id: 'm1', kind: 'image', url: '/static/p3/prop.png', origin: 'manual', label: '道具' }
  const kept = mediaForSend([...allChars, manual], { narration: '白色折紙鶴特寫' }, { cast, dialogues: [], scenes, shotScene: undefined })
  assert.ok(kept.includes(manual), 'manual items untouched')
  assert.ok(!kept.some((m) => m.origin === 'scene_auto'), 'no scene assigned: none added')
})

test('④ default shot length = dialogue + 1.5s, clamped 5–15', () => {
  assert.equal(defaultShotSeconds(0), 5)
  assert.equal(defaultShotSeconds(2.36), 5)
  assert.equal(defaultShotSeconds(4.2), 6)
  assert.equal(defaultShotSeconds(9.9), 12)
  assert.equal(defaultShotSeconds(30), 15)
})

test('④ wavSeconds reads PCM WAV length from the header', () => {
  const rate = 24000, secs = 1.5, n = rate * secs
  const buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf)
  const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)) }
  str(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); str(8, 'WAVE'); str(12, 'fmt '); v.setUint32(16, 16, true)
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true)
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, n * 2, true)
  assert.equal(wavSeconds(buf), 1.5)
  assert.equal(wavSeconds(new ArrayBuffer(10)), null)
  v.setUint32(28, 0, true)
  assert.equal(wavSeconds(buf), null, 'corrupt header with byteRate 0 must not divide by zero')
})

test('④ applyDialogueDurations never overwrites a manual length', () => {
  const shots = [{ id: 'a', durationSec: 8 }, { id: 'b', durationSec: 8 }, { id: 'c', durationSec: 6 }]
  const out = applyDialogueDurations(shots, { a: 2.4, b: 9.9 }, new Set(['b']))
  assert.deepEqual(out.map((s) => s.durationSec), [5, 8, 6])
  assert.equal(out[2], shots[2], 'shots without dialogue keep identity')
})
