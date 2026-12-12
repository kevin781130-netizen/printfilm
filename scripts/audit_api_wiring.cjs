// Run from the repository root with the backend virtual environment activated.
// No app lifespan, network requests, login, or mutation. Only resolvable calls are checked.
const fs = require('node:fs')
const { execFileSync } = require('node:child_process')
const ts = require('../frontend/node_modules/typescript')
const routes = JSON.parse(execFileSync(process.env.PYTHON || 'python', ['-c', [
  'import contextlib, sys', 'with contextlib.redirect_stdout(sys.stderr): from app.main import app',
  'import json',
  'print(json.dumps([(r.path, sorted(r.methods)) for r in app.routes if getattr(r, "methods", None)]))',
].join('\n')], { cwd: 'backend', encoding: 'utf8' }))

const calls = new Set(['api', 'request', 'requestToolJson', 'fetch', 'requestResponse', 'uploadFile', 'createJsonRequester()'])
const files = execFileSync('git', ['ls-files', '-z', 'frontend/src', 'admin/src'], {encoding: 'utf8'}).split('\0')
const stats = {frontend: 0, admin: 0, unresolved: 0, mismatch: 0, buttonsToReview: 0}
const matched = new Set()
for (const file of files.filter(f => /\.tsx?$/.test(f))) {
  const src = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
  const constants = new Map()
  const production = file.endsWith('/productionApi.ts')
  const marketplace = file.includes('/features/marketplace/')
  let branch = true
  function pathOf(n) {
    if (!n) return '*'
    if (ts.isStringLiteralLike(n)) return n.text
    if (ts.isTemplateExpression(n)) {
      return n.head.text + n.templateSpans.map(s => pathOf(s.expression) + s.literal.text).join('')
    }
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      return pathOf(n.left) + pathOf(n.right)
    }
    if (ts.isConditionalExpression(n) && [n.whenTrue, n.whenFalse].every(x => /^[?]|^$/.test(pathOf(x)))) return ''
    if (ts.isConditionalExpression(n)) return pathOf(branch ? n.whenTrue : n.whenFalse)
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression)) return constants.get(n.expression.text) || '*'
    return constants.get(n.getText(src)) ?? '*'
  }

  function inspect(n) {
    const name = n.expression.getText(src)
    const wrapper = production && ['get','post'].includes(name)
    if (!wrapper && !calls.has(name)) return
    const [first, second] = n.arguments
    if (!first) return
    const seen = new Set()
    // Pair the true/false alternatives of a URL and its method when both use the same guard.
    for (branch of [true, false]) {
      const arg = first
      let path = pathOf(arg).replace(/^\*\/api\//, '/api/').split('?')[0]
      if (marketplace && file.startsWith('frontend/') && name === 'request' && path.startsWith('/')) {
        path = '/api/marketplace' + path
      }
      const options = n.arguments.slice(1).map(x => x.getText(src)).join(' ')
      const explicit = options.match(/\bmethod\s*:\s*['"](\w+)/)?.[1]
      let method = explicit || 'GET'
      if (wrapper) method = name.toUpperCase()
      if (name === 'uploadFile') method = 'POST'
      if (marketplace && name === 'request' && second) method = pathOf(second)
      if (seen.has(method + path)) continue
      seen.add(method + path)
      const where = file + ':' + (src.getLineAndCharacterOfPosition(n.getStart()).line + 1)
      if ((name === 'fetch' && second && ts.isIdentifier(second)) || !path.startsWith('/api/') || /[^/]\*/.test(path) || method === '*' || (!explicit && /\bmethod\b/.test(options))) {
        stats.unresolved++
        if (process.argv.includes('--verbose')) console.log('REVIEW', where, method, path)
        continue
      }
      const parts = path.split('/')
      const match = routes.find(([pattern, verbs]) => {
        const segments = pattern.split('/')
        return verbs.includes(method) && parts.length === segments.length &&
          segments.every((s, i) => s.startsWith('{') || s === parts[i])
      })
      if (match) {
        stats[file.split('/')[0]]++
        matched.add(method + ' ' + match[0])
      } else {
        stats.mismatch++
        console.log('MISMATCH', where, method, path)
      }
    }
  }

  function walk(n) {
    if (ts.isVariableDeclaration(n) && n.initializer) {
      const init = n.initializer
      branch = false
      const path = pathOf(ts.isArrowFunction(init) ? init.body : init)
      branch = true
      const other = pathOf(ts.isArrowFunction(init) ? init.body : init)
      if (path === other && (path.startsWith('/api/') || path === '')) constants.set(n.name.getText(src), path)
      else constants.delete(n.name.getText(src))
    }
    if (ts.isCallExpression(n)) inspect(n)
    if ((ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) && /^(button|Button)$/.test(n.tagName.getText(src))) {
      const attrs = n.attributes.properties.map(a => a.name?.getText(src) || 'spread')
      if (!attrs.some(a => /^(on[A-Z]|disabled|spread|asChild|form|to$|href$)/.test(a)) && !/type=["']submit/.test(n.getText(src))) {
        stats.buttonsToReview++
        console.log('BUTTON', file + ':' + (src.getLineAndCharacterOfPosition(n.getStart()).line + 1))
      }
    }
    ts.forEachChild(n, walk)
  }
  walk(src)
}
console.log({...stats, distinctOperations: matched.size})
if (stats.mismatch) process.exitCode = 1
