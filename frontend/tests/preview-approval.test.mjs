import assert from 'node:assert/strict'
import test from 'node:test'

import {
  approvalKey,
  approveScript,
  generateGate,
  readApproval,
  scriptFingerprint,
  shotOverviewRows,
} from '../src/lib/previewApproval.ts'

function memStorage() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => m.set(k, String(v)),
    removeItem: (k) => m.delete(k),
    keys: () => [...m.keys()],
  }
}

function shot(no, extra = {}) {
  return {
    id: no * 10, shot_no: no, duration: 5, narration: `旁白${no}`, overlay_title: '', overlay_subtitle: '',
    img_prompt: `img${no}`, video_prompt: `vid${no}`, segment_script: '', camera: 'pan', bgm_mood: 'calm',
    image_url: null, video_url: null, audio_url: null, status: 'pending', version: 1, ...extra,
  }
}

function project(extra = {}) {
  return {
    id: 7, title: 't', source_text: '原始脚本', character_bible: '', style_prompt: 's', character_prompt: '',
    extra_prompt: '', shots: [shot(2), shot(1, { image_url: '/a.png' })], ...extra,
  }
}

test('fingerprint is stable, order-independent, and ignores generation outputs', () => {
  const a = scriptFingerprint(project())
  assert.match(a, /^[0-9a-f]{16}$/)
  assert.equal(scriptFingerprint(project()), a)
  const reordered = project({ shots: [...project().shots].reverse() })
  assert.equal(scriptFingerprint(reordered), a)
  const generated = project({ shots: project().shots.map((s) => ({ ...s, image_url: '/x.png', status: 'done', version: 9, video_url: '/v.mp4' })) })
  assert.equal(scriptFingerprint(generated), a)
})

for (const [label, edit] of [
  ['narration', (p) => { p.shots[0].narration += '！' }],
  ['duration', (p) => { p.shots[1].duration = 6 }],
  ['img_prompt', (p) => { p.shots[0].img_prompt = 'changed' }],
  ['video_prompt', (p) => { p.shots[0].video_prompt = 'changed' }],
  ['segment_script', (p) => { p.shots[1].segment_script = '@duration 3' }],
  ['camera', (p) => { p.shots[1].camera = 'zoom' }],
  ['overlay_title', (p) => { p.shots[1].overlay_title = '标题' }],
  ['source_text', (p) => { p.source_text = '新脚本' }],
  ['style_prompt', (p) => { p.style_prompt = 'noir' }],
  ['shot added', (p) => { p.shots.push(shot(3)) }],
  ['shot removed', (p) => { p.shots.pop() }],
]) {
  test(`editing ${label} invalidates approval`, () => {
    const st = memStorage()
    const p = project()
    approveScript(st, p, new Date('2026-12-29T06:00:00Z'))
    assert.ok(readApproval(st, p))
    const edited = structuredClone(p)
    edit(edited)
    assert.notEqual(scriptFingerprint(edited), scriptFingerprint(p))
    assert.equal(readApproval(st, edited), null)
  })
}

test('approval record: key holds project id and hash; time and hash prefix readable', () => {
  const st = memStorage()
  const p = project()
  const rec = approveScript(st, p, new Date('2026-12-29T06:00:00Z'))
  const hash = scriptFingerprint(p)
  assert.equal(approvalKey(7, hash), `filmprint.previewApproval.v1.7.${hash}`)
  assert.deepEqual(st.keys(), [approvalKey(7, hash)])
  assert.deepEqual(rec, { projectId: 7, hash, approvedAt: '2026-12-29T06:00:00.000Z' })
  assert.deepEqual(readApproval(st, p), rec)
  assert.equal(readApproval(st, { ...p, id: 8 }), null)
})

test('corrupt or mismatched stored records are not treated as approval', () => {
  const st = memStorage()
  const p = project()
  const key = approvalKey(7, scriptFingerprint(p))
  st.setItem(key, '{not json')
  assert.equal(readApproval(st, p), null)
  st.setItem(key, JSON.stringify({ projectId: 7, hash: 'deadbeefdeadbeef', approvedAt: '2026-12-29T06:00:00.000Z' }))
  assert.equal(readApproval(st, p), null)
  st.setItem(key, JSON.stringify({ projectId: 8, hash: scriptFingerprint(p), approvedAt: '2026-12-29T06:00:00.000Z' }))
  assert.equal(readApproval(st, p), null)
  assert.equal(readApproval(null, p), null)
})

test('generate gate: blocked only while script confirmation is pending and not approved', () => {
  assert.deepEqual(generateGate({ needsScriptConfirm: true, approved: false }), { blocked: true, reason: 'pending' })
  assert.deepEqual(generateGate({ needsScriptConfirm: true, approved: true }), { blocked: false, reason: null })
  assert.deepEqual(generateGate({ needsScriptConfirm: false, approved: false }), { blocked: false, reason: null })
})

test('overview lists every shot in order with placeholder when image is missing', () => {
  const rows = shotOverviewRows(project().shots)
  assert.equal(rows.length, 2)
  assert.deepEqual(rows.map((r) => r.shotNo), [1, 2])
  assert.deepEqual(rows[0], { key: 10, shotNo: 1, imageUrl: '/a.png', version: 1, placeholder: false, narration: '旁白1', duration: 5, status: 'pending' })
  assert.equal(rows[1].placeholder, true)
  assert.equal(rows[1].imageUrl, null)
  assert.deepEqual(shotOverviewRows([]), [])
})

test('StoryboardPage wires the gate into the generate CTA, the generate action and the overview', async () => {
  const { readFile } = await import('node:fs/promises')
  const src = await readFile(new URL('../src/pages/studio/StoryboardPage.tsx', import.meta.url), 'utf8')
  assert.match(src, /generateGate\(\{ needsScriptConfirm: needsScriptConfirm && isFullPipeline, approved: Boolean\(approval\) \}\)/)
  assert.match(src, /readApproval\(browserApprovalStorage\(\), project\)/)
  assert.match(src, /disabled=\{busy \|\| running \|\| \(shots\.length > 0 && gate\.blocked\)\}\s*\n\s*onClick=\{\(\) =>\s*\n\s*shots\.length === 0 \? nav/)
  assert.match(src, /async function continueGenerate\(\) \{\n    if \(!project\) return\n    if \(gate\.blocked\) return\n/)
  assert.match(src, /: gate\.blocked\n\s*\? st\("待确认：请先确认通过"\)/)
  assert.match(src, /approveScript\(storage, project\)/)
  assert.match(src, /shotOverviewRows\(project\.shots\)\.map/)
  assert.match(src, /approval\.hash\.slice\(0, 8\)/)
})
