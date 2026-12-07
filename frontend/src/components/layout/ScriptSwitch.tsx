import { useI18n } from '../../i18n'
import type { ChineseScript } from '../../i18n'

/** 中文字形切換（設定頁）：繁體（預設）/ 簡體。選項標籤以各自字形顯示，不受轉換影響。 */
export default function ScriptSwitch() {
  const { locale, script, setScript, t } = useI18n()
  if (locale !== 'zh') return null
  const options: { id: ChineseScript; label: string }[] = [
    { id: 'zh-Hant', label: '繁體中文' },
    { id: 'zh-Hans', label: '简体中文' },
  ]
  return (
    <div className="pf-nav-lang pf-script-switch" role="group" aria-label={t('settings.script')} data-no-convert>
      {options.map((option) => (
        <button key={option.id} type="button" className={script === option.id ? 'is-active' : undefined} aria-pressed={script === option.id} onClick={() => setScript(option.id)}>
          {option.label}
        </button>
      ))}
    </div>
  )
}
