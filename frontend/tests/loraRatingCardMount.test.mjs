import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const page = readFileSync(new URL('../src/features/printfilm-studio/PrintfilmStudioPage.tsx', import.meta.url), 'utf8')

test('opens a scoped dialog only for restricted targets resolved by the server', () => {
  assert.match(page, /import \{ LoraRatingCardDialog \}/)
  assert.match(page, /filenames\.map\(lookupLoraRatingTarget\)/)
  assert.match(page, /targets\.filter\(target => target\.restricted === true\)\.map\(target => target\.id\)/)
  assert.match(page, /<LoraRatingCardDialog key=\{ratingScope\} ids=\{currentRating\.ids\}/)
})

test('denies submission without a scoped grant and never submits from the dialog', () => {
  assert.match(page, /ratingGrant\?\.scope === ratingScope/)
  assert.match(page, /if \(currentRating\.ids\.length && !validRatingGrant\) \{\s*setRatingOpen\(true\)\s*return/)
  assert.match(page, /runStudioTool\(\{ \.\.\.\(validRatingGrant\?\.allowRestricted === true && validRatingGrant\.restrictedAckIds\.length/)
  assert.match(page, /onClose=\{\(\) => \{ setRatingGrant\(null\); setRatingOpen\(false\) \}\}/)
  assert.doesNotMatch(page.match(/<LoraRatingCardDialog[\s\S]*?\/>/)[0], /runNodeGeneration|runStudioTool/)
})
