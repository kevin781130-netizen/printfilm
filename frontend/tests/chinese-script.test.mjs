import test from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import { loadScriptConverter } from '../src/i18n/scriptConverter.ts'
import {
  DEFAULT_SCRIPT, SCRIPT_STORAGE_KEY, conversionActive, htmlLangFor, isScript, readStoredScript, writeStoredScript,
} from '../src/i18n/chineseScript.ts'
import { createScriptDom } from '../src/i18n/scriptDom.ts'

// 直接使用正式的轉換器載入函式（含台灣用語與「帳」後處理），測的就是實際行為
const convert = await loadScriptConverter()
const memoryStorage = (initial = {}) => { const m = { ...initial }; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v) }, m } }
const tick = () => new Promise((r) => setTimeout(r, 0))
/** 建立 jsdom 頁面與已啟動的轉換器。 */
function page(html) {
  const dom = new JSDOM(`<!doctype html><html><head><title>影片产线</title></head><body>${html}</body></html>`)
  const win = dom.window
  const calls = { alert: [], confirm: [] }
  win.alert = (m) => { calls.alert.push(m) }; win.confirm = (m) => { calls.confirm.push(m); return true }; win.prompt = () => null
  let converts = 0
  const dm = createScriptDom({ convert: (t) => { converts += 1; return convert(t) }, win })
  return { win, doc: win.document, dm, calls, count: () => converts }
}

test('字形偏好：預設繁體；非法值與儲存失敗回到預設；寫入後可讀回', () => {
  assert.equal(DEFAULT_SCRIPT, 'zh-Hant')
  assert.equal(readStoredScript(memoryStorage()), 'zh-Hant')
  assert.equal(readStoredScript(memoryStorage({ [SCRIPT_STORAGE_KEY]: 'junk' })), 'zh-Hant')
  assert.equal(readStoredScript({ getItem() { throw new Error('denied') } }), 'zh-Hant')
  const s = memoryStorage(); writeStoredScript('zh-Hans', s)
  assert.equal(s.m[SCRIPT_STORAGE_KEY], 'zh-Hans'); assert.equal(readStoredScript(s), 'zh-Hans')
  assert.doesNotThrow(() => writeStoredScript('zh-Hant', { setItem() { throw new Error('quota') } }))
  assert.equal(isScript('zh-Hant'), true); assert.equal(isScript('zh'), false)
})

test('只有「中文介面 + 繁體」才轉換；html lang 隨字形變化', () => {
  assert.equal(conversionActive('zh', 'zh-Hant'), true)
  assert.equal(conversionActive('zh', 'zh-Hans'), false)
  assert.equal(conversionActive('en', 'zh-Hant'), false)
  assert.deepEqual([htmlLangFor('zh', 'zh-Hant'), htmlLangFor('zh', 'zh-Hans'), htmlLangFor('en', 'zh-Hant')], ['zh-TW', 'zh-CN', 'en'])
})

test('OpenCC 台灣用語：常見介面詞彙', () => {
  const cases = { 影片产线: '影片產線', 资产确认: '資產確認', 默认模型: '預設模型', 项目设置: '專案設定', 软件: '軟體', 服务器: '伺服器', 取消: '取消', 自动回写已放弃: '自動回寫已放棄', 账号: '帳號', 账单: '帳單' }
  for (const [simp, trad] of Object.entries(cases)) assert.equal(convert(simp), trad)
})

test('轉換文字節點、placeholder/title/aria-label/alt 與 document.title', () => {
  const { doc, dm } = page('<main><h1>影片产线</h1><p>资产确认 <b>已完成</b></p><button aria-label="取消任务" title="重试">重试</button><input placeholder="搜索节点"><img alt="分镜预演"></main>')
  dm.start()
  assert.equal(doc.querySelector('h1').textContent, '影片產線')
  assert.equal(doc.querySelector('p').textContent, '資產確認 已完成')
  const btn = doc.querySelector('button'); assert.deepEqual([btn.getAttribute('aria-label'), btn.getAttribute('title'), btn.textContent], ['取消任務', '重試', '重試'])
  assert.equal(doc.querySelector('input').getAttribute('placeholder'), '搜尋節點')
  assert.equal(doc.querySelector('img').getAttribute('alt'), '分鏡預演')
  assert.equal(doc.title, '影片產線')
  dm.stop()
})

test('使用者輸入的內容不轉換：input/textarea/contenteditable/ProseMirror/data-no-convert/code/pre', () => {
  const { doc, dm } = page('<textarea>林岚走进雨夜窄巷</textarea><input value="用户输入" placeholder="请输入"><div contenteditable="true">编辑中的剧本</div><div class="ProseMirror"><p>编辑器内容</p></div><span data-no-convert>简体中文</span><pre>{"status":"FAIL","message":"视频损坏"}</pre><code>服务器</code><p id="ui">视频生成</p>')
  dm.start()
  assert.equal(doc.querySelector('textarea').value, '林岚走进雨夜窄巷')
  assert.equal(doc.querySelector('input').value, '用户输入')
  assert.equal(doc.querySelector('input').getAttribute('placeholder'), '請輸入') // placeholder 屬於介面文案，仍轉換
  assert.equal(doc.querySelector('[contenteditable]').textContent, '编辑中的剧本')
  assert.equal(doc.querySelector('.ProseMirror').textContent, '编辑器内容')
  assert.equal(doc.querySelector('[data-no-convert]').textContent, '简体中文')
  assert.equal(doc.querySelector('pre').textContent, '{"status":"FAIL","message":"视频损坏"}')
  assert.equal(doc.querySelector('code').textContent, '服务器')
  assert.equal(doc.querySelector('#ui').textContent, '影片生成')
  dm.stop()
})

test('之後的變動也會轉換：新增節點、React 式文字更新、屬性變更；自己的寫入不造成無限迴圈', async () => {
  const { doc, dm, count } = page('<div id="app"><p id="s">状态：生成中</p></div>')
  dm.start(); const after = count()
  assert.equal(doc.querySelector('#s').textContent, '狀態：生成中')
  await tick(); await tick(); assert.equal(count(), after) // 自己寫入的變動事件被辨識，不再次轉換
  // React 把文字更新為新的簡体原文
  doc.querySelector('#s').firstChild.data = '状态：已取消'; await tick()
  assert.equal(doc.querySelector('#s').textContent, '狀態：已取消')
  // 動態新增（例如後端錯誤訊息、彈窗）
  const el = doc.createElement('div'); el.innerHTML = '<span title="网络错误">连接服务器失败</span>'; doc.querySelector('#app').append(el); await tick()
  assert.equal(el.textContent, '連線伺服器失敗'); assert.equal(el.firstChild.getAttribute('title'), '網路錯誤')
  doc.querySelector('#s').setAttribute('title', '重试任务'); await tick()
  assert.equal(doc.querySelector('#s').getAttribute('title'), '重試任務')
  dm.stop()
})

test('切回簡體：還原所有文字與屬性為原文；之後可再次切到繁體', async () => {
  const { doc, dm } = page('<p id="a">默认模型</p><button title="导出画布包">导出</button>')
  dm.start(); assert.equal(doc.querySelector('#a').textContent, '預設模型')
  dm.stop()
  assert.equal(doc.querySelector('#a').textContent, '默认模型')
  assert.equal(doc.querySelector('button').getAttribute('title'), '导出画布包'); assert.equal(doc.querySelector('button').textContent, '导出')
  assert.equal(dm.active, false)
  await tick(); assert.equal(doc.querySelector('#a').textContent, '默认模型') // 停止後不再轉換
  dm.start(); assert.equal(doc.querySelector('#a').textContent, '預設模型'); assert.equal(dm.active, true); dm.stop()
})

test('已是繁體或不含中文的文字不被改動', () => {
  const { doc, dm } = page('<p id="a">已經是繁體</p><p id="b">Generate video 123</p><p id="c"></p>')
  dm.start()
  assert.deepEqual([...doc.querySelectorAll('p')].map((p) => p.textContent), ['已經是繁體', 'Generate video 123', ''])
  dm.stop()
})

test('原生 alert/confirm 的訊息也轉換，停止後還原', () => {
  const { win, dm, calls } = page('<p>x</p>')
  dm.start(); win.confirm('取消该镜头进行中的视频任务？'); win.alert('请求失败')
  assert.deepEqual(calls.confirm, ['取消該鏡頭進行中的影片任務？']); assert.deepEqual(calls.alert, ['請求失敗'])
  dm.stop(); win.confirm('取消任务'); assert.equal(calls.confirm.at(-1), '取消任务')
})

test('ProductionPanel 實際文案（來自後端契約與面板）轉為繁體後仍可辨識', () => {
  const { doc, dm } = page('<div class="pf-production"><li class="pf-stage"><b>资产确认</b><em>已完成</em><small>QC PASS，已回写画布</small></li><button>生成视频</button><button>取消</button><button>重试</button><p>自动回写已放弃：canvas storage unavailable</p></div>')
  dm.start()
  assert.equal(doc.querySelector('b').textContent, '資產確認'); assert.equal(doc.querySelector('small').textContent, 'QC PASS，已回寫畫布')
  assert.deepEqual([...doc.querySelectorAll('button')].map((b) => b.textContent), ['生成影片', '取消', '重試'])
  assert.equal(doc.querySelector('p').textContent, '自動回寫已放棄：canvas storage unavailable'); dm.stop()
})

test('first visit defaults to Chinese even when the browser language is English', async () => {
  const store = new Map()
  globalThis.window = {}
  globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) }
  const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  Object.defineProperty(globalThis, 'navigator', { value: { language: 'en-US', languages: ['en-US'] }, configurable: true })
  try {
    const { detectLocale, DEFAULT_LOCALE, LOCALE_STORAGE_KEY } = await import('../src/i18n/detect.ts')
    assert.equal(DEFAULT_LOCALE, 'zh')
    assert.equal(detectLocale(), 'zh')
    store.set(LOCALE_STORAGE_KEY, 'en')
    assert.equal(detectLocale(), 'en')
  } finally {
    delete globalThis.window
    delete globalThis.localStorage
    if (originalNavigator) Object.defineProperty(globalThis, 'navigator', originalNavigator)
    else delete globalThis.navigator
  }
})

test('「脚本／腳本」不被譯成 IT 詞「指令碼」（劇本腳本，不是 script 指令）', () => {
  for (const text of ['脚本', '腳本', '分镜脚本', '腳本與分鏡', '导演台脚本输入']) {
    assert.ok(!convert(text).includes('指令碼'), `${text} → ${convert(text)}`)
    assert.ok(convert(text).includes('腳本'), `${text} → ${convert(text)}`)
  }
})
