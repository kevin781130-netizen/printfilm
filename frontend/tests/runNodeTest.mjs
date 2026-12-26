/**
 * Node 測試的 TAP 摘要 adapter（僅供 VERA --test-cmd 使用；npm test 不經過此檔）。
 * 實際執行 `node --experimental-strip-types --test --test-reporter=tap <file>`，
 * 從 TAP 的 `# pass N` / `# fail N` 計數印出 summary；子行程失敗、計數解析失敗或
 * 有任何 fail 皆以非零結束——不偽造通過證據。
 */
import { spawnSync } from 'node:child_process'

const file = process.argv[2]
if (!file) {
  console.error('usage: node tests/runNodeTest.mjs <test-file>')
  process.exit(2)
}

const started = Date.now()
const result = spawnSync(
  process.execPath,
  ['--experimental-strip-types', '--test', '--test-reporter=tap', file],
  { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
)
const output = `${result.stdout ?? ''}\n${result.stderr ?? ''}`

const passMatch = output.match(/^# pass (\d+)$/m)
const failMatch = output.match(/^# fail (\d+)$/m)
const seconds = ((Date.now() - started) / 1000).toFixed(2)
if (result.status !== 0 || !passMatch || !failMatch) {
  process.stdout.write(output)
  console.error('runNodeTest: child failed or TAP counts missing')
  // 計數缺失一律 exit(1)，不因子行程 exit 0 而放行（fail-closed；
  // 同款修法見 fp180/fe1-fix1 a12d571，FP180-FE4-FIX1 缺口6）。
  process.exit(1)
}
if (Number(failMatch[1]) > 0 || Number(passMatch[1]) === 0) {
  process.stdout.write(output)
  console.error(`runNodeTest: ${passMatch[1]} passed, ${failMatch[1]} failed`)
  process.exit(1)
}
console.log(`${passMatch[1]} passed in ${seconds}s`)
