import test from 'node:test'
import assert from 'node:assert/strict'
import { buildStoryboardMarkdown } from '../src/lib/storyboardMarkdown.ts'

test('exports selected shots with current layers and keeps content inside its section', () => {
  const shot = { id: 'a', shot_no: 4, durationSec: 6, selected: true, narration: '入場', visual: '桌上有杯', cameraMovement: 'pan' }
  const markdown = buildStoryboardMarkdown([{ ...shot, shot_no: 3, selected: false }, shot], () => ({
    scene: { slot: 2, reverse: true },
    dialogue: [{ roleSlot: 1, text: '早安' }],
    media: [{ kind: 'image', label: '三視圖', url: '/static/private.png' }],
    prompt: 'A slow pan.\n## Another line',
  }))
  for (const text of ['鏡 4 · 6 秒', '場景 2（含反打角）', '桌上有杯', '    搖', '角色 1：早安', 'image · 三視圖', '    ## Another line']) {
    assert.ok(markdown.includes(text), text)
  }
  assert.doesNotMatch(markdown, /鏡 3|private\.png/)
})

test('legacy shot leaves unrecorded layers unmarked by any camera or character inference', () => {
  const markdown = buildStoryboardMarkdown([{ id: 'a', shot_no: 1, durationSec: 5, selected: true }], () => ({ dialogue: [], media: [] }))
  assert.match(markdown, /相機（分鏡設定）\n\n    未標註/)
  assert.match(markdown, /人物台詞\n\n    未標註/)
})
