import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { confirmationCardEmptyText, parseConfirmationCardStatus } from '../src/features/director-console/confirmationCardStatus.ts'

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

test('P2-1 Solo 模式不渲染加群浮動鈕，且導演台 CSS 強制隱藏 FAB', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /\{!isLocalSoloMode\(\) && <WeChatGroupFab \/>}/)
  const css = read('../src/features/director-console/directorConsole.css')
  assert.match(css, /body:has\(\.dc-page\) \.pf-wx-fab-root \{\s*display: none;/)
})

test('P2-2 兩欄撐寬、標題區直排、藥丸對比度與錨定狀態不重疊', () => {
  const css = read('../src/features/director-console/directorConsole.css')
  assert.match(css, /\.dc-grid \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1\.55fr\) minmax\(320px, 1fr\);/)
  assert.match(css, /\.dc-grid > \.pf-card > \.pf-section-head \{\s*flex-direction: column;/)
  assert.match(css, /\.dc-timeline li \{[^}]*background: rgba\(74, 108, 247, \.42\);[^}]*color: #ffffff;/s)
  assert.match(css, /\.dc-view-card h3 \{[^}]*min-width: 0;[^}]*overflow-wrap: anywhere;/s)
  assert.match(css, /\.dc-view-badge \{\s*flex: none;/)
  assert.match(css, /\.dc-lock-state \{[^}]*line-height: 1\.6;/s)
})

test('P2-3 配音介面不再外露開發備註 TODO 字串', () => {
  const panel = read('../src/features/director-console/LipsyncFinalPreviewPanel.tsx')
  assert.doesNotMatch(panel, /ttsVoices\.ts TODO/)
  assert.doesNotMatch(panel, /TODO/)
  assert.match(panel, /音色由本機音色清單提供/)
})

test('P2-3 ConfirmationCardPanel 已掛載於導演台步驟 3／4 且唯讀（無寫入呼叫）', () => {
  const page = read('../src/features/director-console/DirectorConsolePage.tsx')
  assert.match(page, /import ConfirmationCardPanel from '\.\/ConfirmationCardPanel'/)
  assert.match(page, /\(step === 'turnaround' \|\| step === 'final'\) && <ConfirmationCardPanel projectId=\{projectId\} \/>/)
  const panel = read('../src/features/director-console/ConfirmationCardPanel.tsx')
  assert.match(panel, /aria-label="人類確認卡"/)
  assert.doesNotMatch(panel, /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/)
})

test('parseConfirmationCardStatus 只接受含 card_id 與 status 的回應', () => {
  assert.deepEqual(
    parseConfirmationCardStatus({ card_id: 'c1', status: 'pending', operation: 'generation_schedule', expires_at: '2026-01-01T00:00:00Z' }),
    { cardId: 'c1', status: 'pending', operation: 'generation_schedule', expiresAt: '2026-01-01T00:00:00Z' },
  )
  assert.equal(parseConfirmationCardStatus({ status: 'pending' }), null)
  assert.equal(parseConfirmationCardStatus('pending'), null)
  assert.match(confirmationCardEmptyText(), /尚無待核准確認卡/)
})
