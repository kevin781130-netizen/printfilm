import type { ReactNode } from 'react'

type Props = {
  /** 左側：編輯與步驟控制。 */
  left: ReactNode
  /** 右側：固定預覽與確認面板（大螢幕 sticky，不隨左側捲動）。 */
  right: ReactNode
}

/** 導演台雙欄工作區：左側編修／選擇，右側固定預覽與確認；窄螢幕自動改為上下堆疊（先左後右）。 */
export default function DirectorSplit({ left, right }: Props) {
  return (
    <div className="dc-split" data-testid="dc-split">
      <div className="dc-left" data-pane="left" aria-label="編輯與步驟控制">
        {left}
      </div>
      <aside className="dc-right" data-pane="right" aria-label="預覽與確認">
        {right}
      </aside>
    </div>
  )
}
