import { WORKBENCH_TABS, type WorkbenchTabKey } from '../../lib/directorWorkflow'

type Props = {
  value: WorkbenchTabKey
  onChange: (key: WorkbenchTabKey) => void
  /** 每個步驟右上的小狀態（例如「5 鏡」「已鎖定」）；沒有就不顯示。 */
  badges?: Partial<Record<WorkbenchTabKey, string>>
}

/** 四步驟分頁導覽：任何時候都可自由切換，不會被卡住。 */
export default function WorkbenchTabs({ value, onChange, badges }: Props) {
  return (
    <div className="dc-tabbar" role="tablist" aria-label="導演台四個步驟">
      {WORKBENCH_TABS.map((tab, index) => (
        <button
          key={tab.key}
          type="button"
          role="tab"
          id={`dc-tab-${tab.key}`}
          aria-selected={value === tab.key}
          aria-controls={`dc-panel-${tab.key}`}
          className={value === tab.key ? 'dc-tab is-active' : 'dc-tab'}
          onClick={() => onChange(tab.key)}
          data-testid={`tab-${tab.key}`}
        >
          <span className="dc-tab-no">{index + 1}</span>
          <span className="dc-tab-label">{tab.label}</span>
          {badges?.[tab.key] ? <span className="dc-tab-badge">{badges[tab.key]}</span> : null}
        </button>
      ))}
    </div>
  )
}
