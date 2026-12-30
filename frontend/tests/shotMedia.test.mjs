// W4144 H3 融合版：單鏡多模態參考條（圖≤9／音≤3／影≤3／合計 12）、一鍵貼合、空鏡防呆、腳本預填、新增鏡頭。
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  MEDIA_LIMITS, addMedia, addShot, canAdd, countMedia, fitCharacterRefs, isEmptyShot, mediaToPlanRefs, mergeParsedShots, prefillShotParams, removeMedia, removeShot,
} from '../src/lib/shotMedia.ts'

const shot = (n, text, extra = {}) => ({ id: `shot-${n}`, shot_no: n, narration: text, visual: '', durationSec: 5, selected: true, ...extra })
const img = (n, origin = 'manual') => ({ id: `i${n}`, kind: 'image', url: `/static/i${n}.png`, origin, label: `圖${n}` })
const aud = (n) => ({ id: `a${n}`, kind: 'audio', url: `/static/a${n}.wav`, origin: 'manual', label: `音${n}` })
const vid = (n) => ({ id: `v${n}`, kind: 'video', url: `/static/v${n}.mp4`, origin: 'manual', label: `影${n}` })

test('limits are 9/3/3 and total 12', () => {
  assert.deepEqual(MEDIA_LIMITS, { image: 9, audio: 3, video: 3, total: 12 })
})

test('single-kind lock: 9 images lock image only; 3 audio lock audio only', () => {
  let items = []
  for (let i = 1; i <= 9; i++) items = addMedia(items, img(i)).items
  assert.equal(canAdd(items, 'image').ok, false)
  assert.equal(canAdd(items, 'audio').ok, true)
  assert.equal(addMedia(items, img(10)).ok, false)
  assert.equal(addMedia(items, img(10)).items.length, 9)
  let audios = []
  for (let i = 1; i <= 3; i++) audios = addMedia(audios, aud(i)).items
  assert.equal(canAdd(audios, 'audio').ok, false)
  assert.equal(canAdd(audios, 'video').ok, true)
  assert.equal(canAdd(audios, 'image').ok, true)
  assert.match(canAdd(audios, 'audio').reason, /3/)
  let videos = []
  for (let i = 1; i <= 3; i++) videos = addMedia(videos, vid(i)).items
  assert.equal(canAdd(videos, 'video').ok, false)
  assert.equal(canAdd(videos, 'audio').ok, true)
})

test('total lock: 9+3 reached 12 locks every kind with H3 message; removing one unlocks', () => {
  let items = []
  for (let i = 1; i <= 6; i++) items = addMedia(items, img(i)).items
  for (let i = 1; i <= 3; i++) items = addMedia(items, aud(i)).items
  for (let i = 1; i <= 3; i++) items = addMedia(items, vid(i)).items
  assert.equal(items.length, 12)
  for (const k of ['image', 'audio', 'video']) {
    const r = canAdd(items, k)
    assert.equal(r.ok, false)
    assert.match(r.reason, /MiniMax-H3/)
    assert.match(r.reason, /12/)
  }
  const fewer = removeMedia(items, 'i1')
  assert.equal(canAdd(fewer, 'image').ok, true)
  assert.equal(canAdd(fewer, 'audio').ok, false) // 音訊仍 3/3
  assert.deepEqual(countMedia(items), { image: 6, audio: 3, video: 3, total: 12 })
})

test('addMedia rejects non /static url and duplicate url', () => {
  assert.equal(addMedia([], { ...img(1), url: 'https://x/y.png' }).ok, false)
  assert.equal(addMedia([], { ...img(1), url: '' }).ok, false)
  const once = addMedia([], img(1)).items
  assert.equal(addMedia(once, { ...img(2), url: img(1).url }).ok, false)
})

test('fit: fills character auto slots at front (max 3), never overwrites manual', () => {
  const shots = [shot(1, '少女走進咖啡店'), shot(2, '她坐下點咖啡')]
  const manual = [img(1), img(2)]
  const res = fitCharacterRefs({ 'shot-1': manual }, shots, ['/static/c1.png', '/static/c2.png', '/static/c3.png', '/static/c4.png'])
  const s1 = res.media['shot-1']
  assert.equal(s1.length, 6)
  assert.deepEqual(s1.slice(0, 4).map((m) => m.origin), ['character_auto', 'character_auto', 'character_auto', 'character_auto'])
  assert.deepEqual(s1.slice(4).map((m) => m.id), ['i1', 'i2'])
  assert.equal(s1.filter((m) => m.origin === 'manual').length, 2)
  assert.equal(res.media['shot-2'].length, 4)
})

test('fit: idempotent and replaces stale auto refs only', () => {
  const shots = [shot(1, '少女走進咖啡店')]
  const a = fitCharacterRefs({}, shots, ['/static/c1.png', '/static/c2.png'])
  const b = fitCharacterRefs(a.media, shots, ['/static/c3.png'])
  assert.deepEqual(b.media['shot-1'].map((m) => m.url), ['/static/c3.png'])
  const c = fitCharacterRefs(b.media, shots, ['/static/c3.png'])
  assert.deepEqual(c.media, b.media)
})

test('fit: empty-scene shots get no character refs and are reported', () => {
  const shots = [shot(1, '空鏡：清晨的城市天際線'), shot(2, '無人的走廊'), shot(3, '純風景，雲層流動'), shot(4, '少女回頭')]
  const res = fitCharacterRefs({}, shots, ['/static/c1.png'])
  assert.equal((res.media['shot-1'] ?? []).length, 0)
  assert.equal((res.media['shot-2'] ?? []).length, 0)
  assert.equal((res.media['shot-3'] ?? []).length, 0)
  assert.equal(res.media['shot-4'].length, 1)
  assert.deepEqual(res.skippedEmpty, ['shot-1', 'shot-2', 'shot-3'])
})

test('isEmptyShot: empty keyword only when no character mentioned', () => {
  assert.equal(isEmptyShot(shot(1, '空鏡：街角')), true)
  assert.equal(isEmptyShot(shot(1, '街角空鏡，主角路過')), false)
  assert.equal(isEmptyShot(shot(1, '少女微笑')), false)
})

test('fit: respects per-shot caps — image cap 9 and total cap 12 — and reports skipped', () => {
  const shots = [shot(1, '少女A'), shot(2, '少女B')]
  const nine = Array.from({ length: 9 }, (_, i) => img(i + 1))
  const twelve = [...Array.from({ length: 6 }, (_, i) => img(i + 1)), aud(1), aud(2), aud(3), vid(1), vid(2), vid(3)]
  const res = fitCharacterRefs({ 'shot-1': nine, 'shot-2': twelve }, shots, ['/static/c1.png', '/static/c2.png'])
  assert.equal(res.media['shot-1'].length, 9)
  assert.equal(res.media['shot-2'].length, 12)
  assert.deepEqual(res.skippedFull, ['shot-1', 'shot-2'])
  // 部分放得下：總數 11 → 只放 1 張
  const eleven = [...Array.from({ length: 5 }, (_, i) => img(i + 1)), aud(1), aud(2), aud(3), vid(1), vid(2), vid(3)]
  const part = fitCharacterRefs({ 'shot-1': eleven }, [shot(1, '少女A')], ['/static/c1.png', '/static/c2.png', '/static/c3.png'])
  assert.equal(part.media['shot-1'].length, 12)
  assert.equal(part.media['shot-1'].filter((m) => m.origin === 'character_auto').length, 1)
})

test('mediaToPlanRefs: auto → character_refs, manual images → refs, /static audio/video → audio/video refs (W4166)', () => {
  const items = [{ ...img(1, 'character_auto'), url: '/static/c1.png' }, img(2), aud(1), vid(1)]
  const out = mediaToPlanRefs(items)
  assert.deepEqual([out.characterRefs, out.refs], [['/static/c1.png'], ['/static/i2.png']])
  assert.deepEqual(out.audioRefs, ['/static/a1.wav'])
  assert.deepEqual(out.videoRefs, ['/static/v1.mp4'])
})

test('prefill: fills the four params from keywords, stable per index', () => {
  const shots = [shot(1, '特寫：少女的眼睛，鏡頭緩緩推近'), shot(2, '全景：俯拍城市夜景，鏡頭向右搖'), shot(3, '她轉身奔跑，攝影機跟拍'), shot(4, '仰拍高樓')]
  const beats = { status: 'ready', revision: 1, beats: [{ beat_id: 'b1', sequence: 1, summary: 's' }, { beat_id: 'b2', sequence: 2, summary: 's' }] }
  const out = prefillShotParams(shots, beats)
  assert.equal(out[0].shotSize, 'close_up'); assert.equal(out[0].cameraMovement, 'push_in')
  assert.equal(out[1].shotSize, 'wide'); assert.equal(out[1].cameraAngle, 'high'); assert.equal(out[1].cameraMovement, 'pan')
  assert.equal(out[2].cameraMovement, 'track')
  assert.equal(out[3].cameraAngle, 'low')
  for (const s of out) { assert.ok(s.shotSize); assert.ok(s.cameraAngle); assert.ok(s.cameraMovement) }
  assert.equal(out[0].beatId, 'b1'); assert.equal(out[3].beatId, 'b2')
  assert.equal(shots[0].shotSize, undefined) // 不改原資料
})

test('prefill: never overwrites manual or already-set fields; no beats → no beatId', () => {
  const shots = [shot(1, '特寫：眼睛，推近', { shotSize: 'wide', manualFields: ['cameraMovement'], cameraMovement: 'static' })]
  const out = prefillShotParams(shots)
  assert.equal(out[0].shotSize, 'wide')
  assert.equal(out[0].cameraMovement, 'static')
  assert.equal(out[0].beatId, undefined)
  // 手動標記但值為空（導演刻意改回「未標註」）也不被填
  const cleared = prefillShotParams([shot(1, '特寫', { manualFields: ['shotSize'] })])
  assert.equal(cleared[0].shotSize, undefined)
})

test('mergeParsedShots keeps manual grammar/duration/media ids by shot id, appends new lines with prefill', () => {
  const prev = [shot(1, '舊', { shotSize: 'wide', manualFields: ['shotSize'], durationSec: 9 })]
  const parsed = [shot(1, '特寫：新文字'), shot(2, '第二鏡')]
  const out = mergeParsedShots(prev, parsed)
  assert.equal(out[0].shotSize, 'wide')
  assert.equal(out[0].durationSec, 9)
  assert.equal(out[0].narration, '特寫：新文字')
  assert.equal(out[1].shotSize, 'medium') // 預填
})

test('addShot appends an unlimited new shot with fresh unique id; removeShot renumbers', () => {
  let shots = Array.from({ length: 5 }, (_, i) => shot(i + 1, `鏡${i + 1}`))
  for (let i = 0; i < 20; i++) shots = addShot(shots)
  assert.equal(shots.length, 25)
  assert.equal(new Set(shots.map((s) => s.id)).size, 25)
  assert.equal(shots[24].shot_no, 25)
  const after = removeShot(shots, shots[2].id)
  assert.equal(after.length, 24)
  assert.deepEqual(after.map((s) => s.shot_no), Array.from({ length: 24 }, (_, i) => i + 1))
})

test('buildPlanRequest: per-shot media drives character_refs/refs; shots without media keep global refs', async () => {
  const { buildPlanRequest } = await import('../src/lib/directorWorkflow.ts')
  const shots = [shot(1, '少女'), shot(2, '空鏡：街角'), shot(3, '另一鏡')]
  const media = {
    'shot-1': [{ ...img(1, 'character_auto'), url: '/static/c1.png' }, img(2), aud(1)],
    'shot-2': [], // 空鏡：貼合後無角色
  }
  const req = buildPlanRequest({ shots, mode: 'short_drama', refCap: 12, selectedModels: ['m'], allowedModels: ['m'], characterRefs: ['/static/g.png'], extraRefs: [], shotMedia: media })
  assert.deepEqual(req.shots[0].character_refs, ['/static/c1.png'])
  assert.deepEqual(req.shots[0].refs, ['/static/i2.png'])
  assert.deepEqual(req.shots[1].character_refs, [])
  assert.deepEqual(req.shots[2].character_refs, ['/static/g.png'])
})
