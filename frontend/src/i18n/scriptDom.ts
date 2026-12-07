/**
 * 繁體轉換的 DOM 套用器：把頁面上已渲染的簡體文字（文字節點與 placeholder／title／aria-label／alt）轉成繁體，
 * 並持續監聽之後的變動（React 重新渲染、後端回傳的錯誤訊息等）。
 *
 * 規則：
 *  - 只改「顯示」：原文記在 WeakMap，切回簡體時還原；不碰 React 的 props／state／資料。
 *  - 使用者自己輸入的內容不轉換：input／textarea／contenteditable／.ProseMirror／[data-no-convert]、code／pre。
 *  - 自己寫入造成的變動事件以「目前值 === 轉換後值」辨識並略過，不會無限迴圈；React 之後寫入新原文則重新轉換。
 */

export type Convert = (text: string) => string

export const CONVERT_ATTRS = ['placeholder', 'title', 'aria-label', 'alt'] as const
const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT', 'CODE', 'PRE', 'NOSCRIPT'])
const SKIP_SELECTOR = '[contenteditable=""],[contenteditable="true"],.ProseMirror,[data-no-convert]'
const HAS_CJK = /[㐀-鿿]/

type Entry = { orig: string; conv: string }

export type ScriptDomOptions = {
  convert: Convert
  /** 轉換範圍的根節點，預設為整份文件。 */
  root?: Node
  /** 注入 window（測試用）；預設為全域 window。 */
  win?: Window & typeof globalThis
}

/** 建立套用器：start() 轉換並監聽，stop() 停止監聽並還原為簡體原文。 */
export function createScriptDom(options: ScriptDomOptions) {
  const win = options.win ?? (globalThis as unknown as Window & typeof globalThis)
  const doc = win.document
  const root: Node = options.root ?? doc.documentElement
  const { convert } = options
  let texts = new WeakMap<Node, Entry>()
  let attrs = new WeakMap<Element, Map<string, Entry>>()
  let observer: MutationObserver | null = null
  let restoreDialogs: (() => void) | null = null

  /** 此節點是否在「不轉換」的範圍內（使用者輸入、編輯器、程式碼）。 */
  const skipped = (node: Node): boolean => {
    const el = node.nodeType === 1 ? (node as Element) : node.parentElement
    if (!el) return true
    if (SKIP_TAGS.has(el.tagName)) return true
    return el.closest?.(SKIP_SELECTOR) != null || el.closest?.('code,pre,textarea') != null
  }

  /** 屬性（placeholder/title/…）是介面文案：只在使用者內容區（編輯器、data-no-convert）內略過，input/textarea 本身的 placeholder 仍轉換。 */
  const attrSkipped = (el: Element): boolean => el.closest?.(SKIP_SELECTOR) != null

  const processText = (node: Node) => {
    const text = node as Text
    const data = text.data
    const known = texts.get(node)
    if (known && data === known.conv) return // 這是我們自己寫入的值
    if (!HAS_CJK.test(data) || skipped(node)) { if (known) texts.delete(node); return }
    const conv = convert(data)
    if (conv === data) { if (known) texts.delete(node); return }
    texts.set(node, { orig: data, conv })
    text.data = conv
  }

  const processAttr = (el: Element, name: string) => {
    const value = el.getAttribute(name)
    if (value == null) return
    const map = attrs.get(el)
    const known = map?.get(name)
    if (known && value === known.conv) return
    if (!HAS_CJK.test(value) || attrSkipped(el)) { map?.delete(name); return }
    const conv = convert(value)
    if (conv === value) { map?.delete(name); return }
    const next = map ?? new Map<string, Entry>()
    next.set(name, { orig: value, conv })
    attrs.set(el, next)
    el.setAttribute(name, conv)
  }

  /** 走訪子樹：轉換所有文字節點與可翻譯屬性。 */
  const walk = (start: Node) => {
    if (start.nodeType === 3) { processText(start); return }
    if (start.nodeType !== 1 && start.nodeType !== 9 && start.nodeType !== 11) return
    if (start.nodeType === 1) for (const name of CONVERT_ATTRS) processAttr(start as Element, name)
    const walker = doc.createTreeWalker(start, 0x1 | 0x4) // SHOW_ELEMENT | SHOW_TEXT
    let cur = walker.nextNode()
    while (cur) {
      if (cur.nodeType === 3) processText(cur)
      else for (const name of CONVERT_ATTRS) processAttr(cur as Element, name)
      cur = walker.nextNode()
    }
  }

  /** 還原：把仍是我們寫入值的節點改回簡體原文。 */
  const revert = (start: Node) => {
    const walker = doc.createTreeWalker(start, 0x1 | 0x4)
    let cur: Node | null = start.nodeType === 3 || start.nodeType === 1 ? start : walker.nextNode()
    const visit = (n: Node) => {
      if (n.nodeType === 3) {
        const e = texts.get(n); if (e && (n as Text).data === e.conv) (n as Text).data = e.orig
      } else if (n.nodeType === 1) {
        const map = attrs.get(n as Element)
        if (map) for (const [name, e] of map) if ((n as Element).getAttribute(name) === e.conv) (n as Element).setAttribute(name, e.orig)
      }
    }
    while (cur) { visit(cur); cur = walker.nextNode() }
  }

  /** 原生 alert／confirm／prompt 的訊息也轉換（它們不在 DOM 內）。 */
  const patchDialogs = () => {
    const original = { alert: win.alert, confirm: win.confirm, prompt: win.prompt }
    win.alert = (message?: unknown) => original.alert.call(win, message == null ? message : convert(String(message))) as never
    win.confirm = (message?: string) => original.confirm.call(win, message == null ? message : convert(message))
    win.prompt = (message?: string, def?: string) => original.prompt.call(win, message == null ? message : convert(message), def)
    return () => { win.alert = original.alert; win.confirm = original.confirm; win.prompt = original.prompt }
  }

  return {
    start() {
      if (observer) return
      walk(root)
      observer = new win.MutationObserver((records) => {
        for (const r of records) {
          if (r.type === 'characterData') processText(r.target)
          else if (r.type === 'attributes') processAttr(r.target as Element, r.attributeName as string)
          else r.addedNodes.forEach((n) => walk(n))
        }
      })
      observer.observe(root, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: [...CONVERT_ATTRS] })
      restoreDialogs = patchDialogs()
    },
    stop() {
      if (!observer) return
      observer.disconnect(); observer = null
      restoreDialogs?.(); restoreDialogs = null
      revert(root)
      texts = new WeakMap(); attrs = new WeakMap()
    },
    get active() { return observer !== null },
  }
}
