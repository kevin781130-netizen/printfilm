// W4189：GPU 確認改成頁內對話框。舊測試原本 stub window.confirm，改用這個 helper 自動回答頁內確認框；
// 同時把 window.confirm 換成會丟錯的版本，任何殘留的原生 confirm 都會讓測試失敗。
export function answerGpuConfirm(dom, decide) {
  dom.window.confirm = () => { throw new Error('window.confirm 不得再使用（W4189）') }
  const doc = dom.window.document
  const obs = new dom.window.MutationObserver(() => {
    const box = doc.querySelector('[data-testid="gpu-confirm"]:not([data-answered])')
    if (!box) return
    box.setAttribute('data-answered', '1')
    const ok = decide(box.textContent)
    box.querySelector(ok ? '[data-testid="gpu-confirm-ok"]' : '[data-testid="gpu-confirm-cancel"]').dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }))
  })
  obs.observe(doc.body, { childList: true, subtree: true })
  return () => obs.disconnect()
}
