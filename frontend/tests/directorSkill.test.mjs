// W4160：導演寫稿 SKILL（.md 可替換）狀態解析與預設退回。
import assert from 'node:assert/strict'
import test from 'node:test'
import { DEFAULT_SKILL_NAME, defaultSkillState, parseSkillState, skillLabel, isValidSkillFile } from '../src/lib/directorSkill.ts'

test('default state is the builtin MiniMax-H3 skill', () => {
  const d = defaultSkillState()
  assert.equal(DEFAULT_SKILL_NAME, 'minimax_h3_director_skill.md')
  assert.equal(d.active, DEFAULT_SKILL_NAME); assert.equal(d.builtin, true); assert.deepEqual(d.available, [DEFAULT_SKILL_NAME]); assert.equal(skillLabel(d), 'minimax_h3_director_skill.md（內建預設）')
})

test('parseSkillState accepts several backend shapes and always lists the active + builtin names', () => {
  const a = parseSkillState({ active: 'my.md', available: ['a.md', 'my.md'], content: '# hi' })
  assert.equal(a.active, 'my.md'); assert.equal(a.builtin, false); assert.equal(a.content, '# hi')
  assert.ok(a.available.includes('my.md') && a.available.includes('a.md') && a.available.includes(DEFAULT_SKILL_NAME))
  assert.equal(skillLabel(a), 'my.md')
  const b = parseSkillState({ current: 'x.md', skills: [{ name: 'x.md' }, { name: 'y.md' }] })
  assert.equal(b.active, 'x.md'); assert.deepEqual(b.available.filter((n) => n !== DEFAULT_SKILL_NAME), ['x.md', 'y.md'])
  const c = parseSkillState({ active: DEFAULT_SKILL_NAME, builtin: true })
  assert.equal(c.builtin, true)
})

test('parseSkillState falls back to the default on garbage; drops non-.md and path-like names', () => {
  for (const bad of [null, undefined, 3, 'x', []]) assert.deepEqual(parseSkillState(bad), defaultSkillState())
  const s = parseSkillState({ active: '../evil.txt', available: ['../evil.md', 'ok.md', 5, 'a/b.md'] })
  assert.equal(s.active, DEFAULT_SKILL_NAME)
  assert.deepEqual(s.available.filter((n) => n !== DEFAULT_SKILL_NAME), ['ok.md'])
})

test('isValidSkillFile only accepts small .md files', () => {
  assert.equal(isValidSkillFile({ name: 'a.md', size: 100 }).ok, true)
  assert.equal(isValidSkillFile({ name: 'a.txt', size: 100 }).ok, false)
  assert.equal(isValidSkillFile({ name: 'a.md', size: 0 }).ok, false)
  assert.equal(isValidSkillFile({ name: 'a.md', size: 600 * 1024 }).ok, false)
})
