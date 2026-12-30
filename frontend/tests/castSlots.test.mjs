// W4148 V2：最多 3 角色（每人頭肩＋三視圖，最多 6 張）依勾選貼合；示範腳本綁定 5 鏡。
import assert from 'node:assert/strict'
import test from 'node:test'
import { MAX_CAST, addCast, castRefUrls, castFromRefs, removeCast, setCastField, syncPrimaryCast, DEMO_SCRIPT_LINES, isPlaceholderNarration, bindScriptToShots } from '../src/lib/castSlots.ts'
import { fitCharacterRefs, prefillShotParams } from '../src/lib/shotMedia.ts'
import { parseDirectorScript } from '../src/lib/directorConsole.ts'

const shot = (n, text) => ({ id: `shot-${n}`, shot_no: n, narration: text, visual: '', durationSec: 5, selected: true })

test('castFromRefs pairs head + sheet from backend urls', () => {
  const c = castFromRefs(['/static/p/char_head.png', '/static/p/char_sheet.png'])
  assert.equal(c.head, '/static/p/char_head.png'); assert.equal(c.sheet, '/static/p/char_sheet.png')
  const swapped = castFromRefs(['/static/p/char_sheet.png', '/static/p/char_head.png'])
  assert.equal(swapped.head, '/static/p/char_head.png'); assert.equal(swapped.sheet, '/static/p/char_sheet.png')
  assert.equal(castFromRefs([]), null)
  const one = castFromRefs(['/static/p/a.png'])
  assert.equal(one.head, '/static/p/a.png'); assert.equal(one.sheet, '')
})

test('addCast stops at 3; removeCast never removes slot 1', () => {
  let cast = [castFromRefs(['/static/a_head.png', '/static/a_sheet.png'])]
  cast = addCast(cast); cast = addCast(cast); cast = addCast(cast)
  assert.equal(cast.length, MAX_CAST); assert.equal(MAX_CAST, 3)
  assert.equal(removeCast(cast, cast[0].id).length, 3)
  assert.equal(removeCast(cast, cast[2].id).length, 2)
})

test('castRefUrls: only enabled characters, head then sheet each, 2/4/6 images', () => {
  let cast = [castFromRefs(['/static/a_head.png', '/static/a_sheet.png'])]
  assert.equal(castRefUrls(cast).length, 2)
  cast = addCast(cast); cast = setCastField(cast, cast[1].id, { head: '/static/b_head.png', sheet: '/static/b_sheet.png' })
  assert.deepEqual(castRefUrls(cast), ['/static/a_head.png', '/static/a_sheet.png', '/static/b_head.png', '/static/b_sheet.png'])
  cast = addCast(cast); cast = setCastField(cast, cast[2].id, { head: '/static/c_head.png', sheet: '/static/c_sheet.png' })
  assert.equal(castRefUrls(cast).length, 6)
  cast = setCastField(cast, cast[1].id, { enabled: false })
  assert.deepEqual(castRefUrls(cast), ['/static/a_head.png', '/static/a_sheet.png', '/static/c_head.png', '/static/c_sheet.png'])
  assert.deepEqual(castRefUrls(setCastField(cast, cast[1].id, { head: 'https://x/y.png' })).filter((u) => u.startsWith('http')), [], 'non-/static rejected')
})

test('syncPrimaryCast fills slot 1 from backend refs and keeps other slots and enabled flag', () => {
  let cast = syncPrimaryCast([], ['/static/a_head.png', '/static/a_sheet.png'])
  assert.equal(cast.length, 1)
  cast = setCastField(cast, cast[0].id, { enabled: false })
  cast = addCast(cast)
  const again = syncPrimaryCast(cast, ['/static/z_head.png', '/static/z_sheet.png'])
  assert.equal(again.length, 2); assert.equal(again[0].enabled, false); assert.equal(again[0].head, '/static/z_head.png')
  assert.equal(syncPrimaryCast([], []).length, 0)
})

test('fit with 6 enabled refs pastes 6 at front of each non-empty shot; honors image cap 9', () => {
  const urls = ['a1', 'a2', 'b1', 'b2', 'c1', 'c2'].map((n) => `/static/${n}.png`)
  const res = fitCharacterRefs({}, [shot(1, '少女走進咖啡店'), shot(2, '空鏡：街角')], urls)
  assert.equal(res.media['shot-1'].length, 6)
  assert.deepEqual(res.media['shot-1'].map((m) => m.url), urls)
  assert.equal(res.media['shot-2'].length, 0)
  const manual8 = Array.from({ length: 8 }, (_, i) => ({ id: `m${i}`, kind: 'image', url: `/static/m${i}.png`, origin: 'manual', label: 'm' }))
  const cap = fitCharacterRefs({ 'shot-1': manual8 }, [shot(1, '少女')], urls)
  assert.equal(cap.media['shot-1'].length, 9, '8 手動 + 1 自動 = 圖片上限 9')
  assert.equal(cap.media['shot-1'].filter((m) => m.origin === 'manual').length, 8)
})

test('demo script has 5 concrete lines and binds to placeholder shots with prefilled params', () => {
  assert.equal(DEMO_SCRIPT_LINES.length, 5)
  assert.ok(DEMO_SCRIPT_LINES.every((l) => l.length > 15))
  assert.equal(isPlaceholderNarration('既有成果鏡 3'), true)
  assert.equal(isPlaceholderNarration('少女走進店裡'), false)
  const placeholders = [1, 2, 3, 4, 5].map((n) => ({ ...shot(n, `既有成果鏡 ${n}`), videoUrl: `/static/s${n}.mp4`, durationSec: 5 }))
  const bound = bindScriptToShots(placeholders, DEMO_SCRIPT_LINES.join('\n'))
  assert.equal(bound.length, 5)
  bound.forEach((s, i) => { assert.equal(s.narration, DEMO_SCRIPT_LINES[i].replace(/^#\s*/, '')); assert.equal(s.videoUrl, `/static/s${i + 1}.mp4`); assert.ok(s.shotSize && s.cameraAngle && s.cameraMovement) })
  assert.equal(bound[0].id, 'shot-1')
})

test('bindScriptToShots: manual fields survive, extra lines add shots, fewer lines drop none silently beyond script', () => {
  const prev = prefillShotParams([{ ...shot(1, 'x'), shotSize: 'wide', manualFields: ['shotSize'] }, shot(2, 'y')])
  const out = bindScriptToShots(prev, '特寫：眼睛\n中景：走路\n全景：街道')
  assert.equal(out.length, 3); assert.equal(out[0].shotSize, 'wide'); assert.equal(out[1].shotSize, 'medium'); assert.equal(out[2].shotSize, 'wide')
  assert.deepEqual(out.map((s) => s.shot_no), [1, 2, 3])
  assert.ok(parseDirectorScript('a\nb').length === 2)
})
