import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  EMPTY_SIX_DRAFT, MAX_SECTION_CHARS, SIX_SECTION_KEYS, checkSixSectionDraft, draftFromView, parseSixSection, sectionTextValid,
} from '../src/lib/sixSection.ts'

const full = (extra = {}) => ({ ...Object.fromEntries(SIX_SECTION_KEYS.map((k) => [k, `內容-${k}`])), ...extra })

test('六段鍵名與順序固定（對齊後端）', () => {
  assert.deepStrictEqual([...SIX_SECTION_KEYS], [
    'subject_definitions', 'summary', 'retention_analysis', 'detailed_description', 'overall_soundscape', 'non_diegetic_music',
  ])
})

test('sectionTextValid：空白／超長／控制字元／非字串一律拒', () => {
  assert.deepStrictEqual([sectionTextValid('ok'), sectionTextValid('多行\n內容\t')], [true, true])
  for (const bad of ['', '  \n', 'x'.repeat(MAX_SECTION_CHARS + 1), 'a\u0000b', 'a\u001bb', 'a\rb', null, 3, undefined]) {
    assert.deepStrictEqual(sectionTextValid(bad), false, String(bad))
  }
  assert.deepStrictEqual(sectionTextValid('x'.repeat(MAX_SECTION_CHARS)), true)
})

test('parseSixSection：缺／損壞 fail-closed，不當作已建', () => {
  assert.deepStrictEqual(parseSixSection(undefined), { status: 'not_built', sections: null })
  assert.deepStrictEqual(parseSixSection({ status: 'not_built', sections: null }), { status: 'not_built', sections: null })
  assert.deepStrictEqual(parseSixSection({ status: 'ready', sections: full() }).status, 'ready')
  const missing = full(); delete missing.summary
  assert.deepStrictEqual(parseSixSection({ status: 'ready', sections: missing }), { status: 'invalid', sections: null })
  assert.deepStrictEqual(parseSixSection({ status: 'ready', sections: full({ extra: 'x' }) }), { status: 'invalid', sections: null })
  assert.deepStrictEqual(parseSixSection({ status: 'ready', sections: full({ summary: '' }) }), { status: 'invalid', sections: null })
  assert.deepStrictEqual(parseSixSection({ status: 'weird', sections: full() }), { status: 'invalid', sections: null })
})

test('checkSixSectionDraft：全空＝不送；半填＝擋並列出缺段；全齊＝trim 後可送', () => {
  assert.deepStrictEqual(checkSixSectionDraft(EMPTY_SIX_DRAFT), { kind: 'empty' })
  const half = { ...EMPTY_SIX_DRAFT, summary: '只填一段' }
  const r = checkSixSectionDraft(half)
  assert.deepStrictEqual(r.kind, 'incomplete')
  assert.deepStrictEqual(r.bad, SIX_SECTION_KEYS.filter((k) => k !== 'summary'))
  const ok = checkSixSectionDraft(full({ summary: '  摘要  ' }))
  assert.deepStrictEqual(ok.kind, 'ok')
  assert.deepStrictEqual(ok.value.summary, '摘要')
  assert.deepStrictEqual(checkSixSectionDraft(full({ non_diegetic_music: '\u0000' })).kind, 'incomplete')
})

test('draftFromView：未建給空草稿、已建回填', () => {
  assert.deepStrictEqual(draftFromView({ status: 'not_built', sections: null }), EMPTY_SIX_DRAFT)
  assert.deepStrictEqual(draftFromView(parseSixSection({ status: 'ready', sections: full() })), full())
})

test('ProductionPanel 存檔路徑接上六段檢查（半填不送）', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.deepStrictEqual(/checkSixSectionDraft\(editSix\)/.test(src), true)
  assert.deepStrictEqual(/six\.kind === 'incomplete'[\s\S]{0,200}return/.test(src), true)
  assert.deepStrictEqual(/fields\.six_section = six\.value/.test(src), true)
})
