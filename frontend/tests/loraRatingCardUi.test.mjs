import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import {
  RATING_CHOICES,
  buildAnswers,
  canConfirm,
  grantCovers,
  grantFromConfirmed,
  initDraft,
  setChecked,
  setRating,
} from '../src/features/printfilm-studio/loraRatingCardLogic.ts'

const card = {
  card_id: 'c'.repeat(32),
  state: 'pending',
  items: [
    { id: 'h3s1-008', name: 'swap', sha256: 'a'.repeat(64), rating_choices: ['general', 'sensitive', 'nsfw'] },
    { id: 'h3s1-058', name: 'combat', sha256: 'b'.repeat(64), rating_choices: ['general', 'sensitive', 'nsfw'] },
  ],
}
const full = () => setRating(setChecked(setRating(setChecked(initDraft(card), 'h3s1-008', true), 'h3s1-008', 'nsfw'), 'h3s1-058', true), 'h3s1-058', 'sensitive')

test('rating choices are exactly the three backend values', () => {
  assert.deepEqual([...RATING_CHOICES], ['general', 'sensitive', 'nsfw'])
})

test('fresh draft has nothing ticked and no rating, so it cannot be submitted', () => {
  const d = initDraft(card)
  assert.ok(canConfirm(card, d) === false)
  assert.ok(buildAnswers(card, d) === null)
})

test('unticked item blocks submission even with a rating chosen', () => {
  let d = full()
  d = setChecked(d, 'h3s1-058', false)
  assert.ok(canConfirm(card, d) === false)
  assert.ok(buildAnswers(card, d) === null)
})

test('ticked item without a rating blocks submission', () => {
  const d = setChecked(setRating(setChecked(initDraft(card), 'h3s1-008', true), 'h3s1-008', 'nsfw'), 'h3s1-058', true)
  assert.ok(canConfirm(card, d) === false)
  assert.ok(buildAnswers(card, d) === null)
})

test('invalid or case-variant ratings are refused client-side', () => {
  for (const bad of ['NSFW', 'whatever', '', null, undefined, 1]) {
    const d = setRating(full(), 'h3s1-058', bad)
    assert.ok(canConfirm(card, d) === false, String(bad))
  }
})

test('draft entry missing for a card item blocks submission', () => {
  const d = full()
  delete d['h3s1-058']
  assert.ok(canConfirm(card, d) === false)
})

test('empty card cannot be confirmed', () => {
  assert.ok(canConfirm({ ...card, items: [] }, {}) === false)
  assert.ok(buildAnswers({ ...card, items: [] }, {}) === null)
})

test('complete draft builds answers in card order with explicit true and the chosen rating', () => {
  assert.deepEqual(buildAnswers(card, full()), [
    { id: 'h3s1-008', checked: true, content_rating: 'nsfw' },
    { id: 'h3s1-058', checked: true, content_rating: 'sensitive' },
  ])
})

test('state helpers do not mutate the previous draft', () => {
  const a = initDraft(card)
  const b = setChecked(a, 'h3s1-008', true)
  assert.ok(a['h3s1-008'].checked === false)
  assert.ok(b['h3s1-008'].checked === true)
})

const confirmed = (over = {}) => ({
  status: 'confirmed', card_id: 'c'.repeat(32), allow_restricted: true, restricted_ack_ids: ['h3s1-008', 'h3s1-058'],
  recorded: [{ id: 'h3s1-008' }, { id: 'h3s1-058' }], ...over,
})

test('confirm result becomes a generation grant only when it is strictly valid', () => {
  assert.deepEqual(grantFromConfirmed(confirmed()), { allowRestricted: true, restrictedAckIds: ['h3s1-008', 'h3s1-058'] })
  for (const bad of [
    confirmed({ allow_restricted: 'true' }), confirmed({ allow_restricted: 1 }), confirmed({ allow_restricted: false }),
    confirmed({ status: 'pending' }), confirmed({ restricted_ack_ids: [] }), confirmed({ restricted_ack_ids: 'h3s1-008' }),
    confirmed({ restricted_ack_ids: [1] }), null, undefined, 'x',
  ]) {
    assert.ok(grantFromConfirmed(bad) === null)
  }
})

test('a grant covers the restricted ids only if every one is acknowledged', () => {
  const g = grantFromConfirmed(confirmed())
  assert.ok(grantCovers(g, ['h3s1-008']) === true)
  assert.ok(grantCovers(g, ['h3s1-008', 'h3s1-099']) === false)
  assert.ok(grantCovers(null, ['h3s1-008']) === false)
  assert.ok(grantCovers(g, []) === true)
})

test('runStudioTool sends the grant only for an explicit true and a non-empty id list', () => {
  const src = readFileSync(new URL('../src/api/tools.ts', import.meta.url), 'utf8')
  assert.match(src, /allowRestricted\?: boolean/)
  assert.match(src, /restrictedAckIds\?: string\[\]/)
  assert.match(src, /payload\.allowRestricted === true/)
  assert.match(src, /body\.append\('allow_restricted', 'true'\)/)
  assert.match(src, /body\.append\('restricted_ack_ids', JSON\.stringify\(payload\.restrictedAckIds\)\)/)
  assert.doesNotMatch(src, /append\('allow_restricted', String/)
})

test('dialog component enforces the ticks client-side and never auto-confirms', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/LoraRatingCardDialog.tsx', import.meta.url), 'utf8')
  assert.match(src, /disabled=\{!ready/)
  assert.match(src, /buildAnswers\(/)
  assert.match(src, /grantFromConfirmed\(/)
  assert.match(src, /cancel\(/)
  assert.doesNotMatch(src, /checked=\{true\}|defaultChecked/)
})

test('ack set must equal the server-resolved restricted ids exactly', () => {
  const expected = ['h3s1-008', 'h3s1-058']
  assert.deepEqual(grantFromConfirmed(confirmed(), expected), { allowRestricted: true, restrictedAckIds: ['h3s1-008', 'h3s1-058'] })
  assert.deepEqual(grantFromConfirmed(confirmed(), ['h3s1-058', 'h3s1-008']), { allowRestricted: true, restrictedAckIds: ['h3s1-008', 'h3s1-058'] })
  for (const [ack, want] of [
    [['h3s1-008'], expected],                                   // 少
    [['h3s1-008', 'h3s1-058', 'h3s1-099'], expected],           // 多
    [['h3s1-008', 'h3s1-099'], expected],                       // 不同
    [['h3s1-008', 'h3s1-008'], ['h3s1-008', 'h3s1-058']],       // 重複湊數
    [['h3s1-008', 'h3s1-008'], ['h3s1-008']],                   // 重複
    [['h3s1-008'], []],                                         // 查詢結果為空
  ]) {
    assert.ok(grantFromConfirmed(confirmed({ restricted_ack_ids: ack }), want) === null, JSON.stringify([ack, want]))
  }
})

test('dialog passes the server-resolved ids into the consistency check', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/LoraRatingCardDialog.tsx', import.meta.url), 'utf8')
  assert.match(src, /grantFromConfirmed\(await api\.confirm\(card\.card_id, answers\), ids\)/)
})

test('no garbled placeholder strings remain in the studio page and the rating-card sources', () => {
  const page = readFileSync(new URL('../src/features/printfilm-studio/PrintfilmStudioPage.tsx', import.meta.url), 'utf8')
  assert.ok(!/\?{4,}/.test(page))
  assert.match(page, /reportError\('無法確認所選 LoRA 的分級狀態，已阻擋送出；請稍後重試，或先移除該 LoRA。'\)/)
  for (const f of ['LoraRatingCardDialog.tsx', 'loraRatingCardLogic.ts', '../../api/loraRatingCards.ts']) {
    assert.ok(!/\?{4,}/.test(readFileSync(new URL(`../src/features/printfilm-studio/${f}`, import.meta.url), 'utf8')), f)
  }
})
