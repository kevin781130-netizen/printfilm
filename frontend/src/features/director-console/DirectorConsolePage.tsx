import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import AppShell from '../../components/layout/AppShell'
import Stepper from '../../components/ui/Stepper'
import { cn } from '../../lib/cn'
import {
  DIRECTOR_STEPS,
  canProceed,
  parseDirectorScript,
  selectedShots,
  shotsToScriptText,
  stepIndex,
  type DirectorShot,
  type DirectorStepKey,
} from '../../lib/directorConsole'
import { fetchDirectorShots } from './directorConsoleApi'
import { productionApi } from '../printfilm-studio/production/productionClient'
import ScriptStagePanel from './ScriptStagePanel'
import StoryboardStagePanel from './StoryboardStagePanel'
import TurnaroundPreviewPanel from './TurnaroundPreviewPanel'
import LipsyncFinalPreviewPanel from './LipsyncFinalPreviewPanel'
import ConfirmationCardPanel from './ConfirmationCardPanel'
import './directorConsole.css'

const SAMPLE_SCRIPT = '# 開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上\n# 轉折：巷口甩尾\n輪胎摩擦地面,煙霧竄起'

/** 導演台：腳本 → 分鏡 → 三視圖 → 鎖臉對嘴成片預覽。 */
export default function DirectorConsolePage() {
  const { id, projectId: projectIdParam } = useParams()
  const projectId = Number(id ?? projectIdParam) || null
  const [step, setStep] = useState<DirectorStepKey>('script')
  const [script, setScript] = useState(SAMPLE_SCRIPT)
  const [shots, setShots] = useState<DirectorShot[]>(() => parseDirectorScript(SAMPLE_SCRIPT))
  const [locked, setLocked] = useState(false)
  const [voice, setVoice] = useState('narrator_calm')
  // FE-1：後端鏡頭載入狀態；本機編輯後 dirty=true 標「未存檔」（本版不新增存檔 API）。
  const [backendLoaded, setBackendLoaded] = useState(false)
  const [backendError, setBackendError] = useState(false)
  const [dirty, setDirty] = useState(false)
  // dirtyRef：fetch 回填時的同步守衛，避免 closure 讀到舊 dirty 而覆蓋使用者編輯。
  const dirtyRef = useRef(false)

  // 切換專案（同路由換參數、元件不重掛）時重置全部狀態，新專案不得殘留舊專案鏡頭／標記。
  useEffect(() => {
    dirtyRef.current = false
    setBackendLoaded(false)
    setBackendError(false)
    setDirty(false)
    setScript(SAMPLE_SCRIPT)
    setShots(parseDirectorScript(SAMPLE_SCRIPT))
  }, [projectId])

  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    void fetchDirectorShots(projectId, (pid, signal) => productionApi.view(pid, signal), controller.signal)
      .then((backendShots) => {
        if (controller.signal.aborted || !backendShots.length || dirtyRef.current) return
        setShots(backendShots)
        setScript(shotsToScriptText(backendShots))
        setBackendLoaded(true)
      })
      .catch(() => {
        if (!controller.signal.aborted) setBackendError(true)
      })
    return () => controller.abort()
  }, [projectId])

  const editScript = (raw: string) => {
    dirtyRef.current = true
    setDirty(true)
    setScript(raw)
  }
  const editShots = (next: DirectorShot[]) => {
    dirtyRef.current = true
    setDirty(true)
    setShots(next)
  }

  const active = selectedShots(shots)
  const currentIndex = stepIndex(step)
  const blocked = useMemo(() => !canProceed(step, shots), [step, shots])

  const go = (delta: number) => {
    const next = DIRECTOR_STEPS[currentIndex + delta]
    if (next) setStep(next.key)
  }

  return (
    <AppShell active={undefined} wide flush hideFooter>
      <div className="dc-page">
        <header className="dc-head">
          <div>
            <p className="dc-kicker">導演台{projectId ? ` · 專案 #${projectId}` : ''}</p>
            <h1>腳本、分鏡、三視圖與對嘴成片的單一工作區</h1>
          </div>
          <Stepper
            steps={DIRECTOR_STEPS.map((item) => ({ key: item.key, label: item.label }))}
            current={currentIndex}
          />
        </header>

        <main className="dc-body">
          {step === 'script' && (
            <ScriptStagePanel
              value={script}
              shots={shots}
              dirty={dirty}
              backendLoaded={backendLoaded}
              backendError={backendError}
              onChangeScript={editScript}
              onChangeShots={editShots}
            />
          )}
          {step === 'storyboard' && (
            <StoryboardStagePanel
              shots={shots}
              dirty={dirty}
              onToggle={(id) => editShots(shots.map((row) => (row.id === id ? { ...row, selected: !row.selected } : row)))}
              onDuration={(id, durationSec) => editShots(shots.map((row) => (row.id === id ? { ...row, durationSec } : row)))}
            />
          )}
          {step === 'turnaround' && (
            <TurnaroundPreviewPanel
              projectId={projectId}
              locked={locked}
              onToggleLock={() => setLocked((value) => !value)}
            />
          )}
          {step === 'final' && (
            <LipsyncFinalPreviewPanel shots={active} locked={locked} voice={voice} onVoiceChange={setVoice} />
          )}
          {(step === 'turnaround' || step === 'final') && <ConfirmationCardPanel projectId={projectId} />}
        </main>

        <footer className="dc-foot">
          <button type="button" className="pf-btn pf-btn-ghost" disabled={currentIndex === 0} onClick={() => go(-1)}>
            <ChevronLeft size={16} aria-hidden /> 上一步
          </button>
          <span className="dc-foot-note">
            已選 {active.length} 鏡
            {locked ? ' · 外觀已鎖定' : ''}
            {backendLoaded ? ' · 後端鏡頭' : ''}
            {dirty ? ' · 未存檔' : ''}
          </span>
          <button
            type="button"
            className={cn('pf-btn pf-btn-lime', blocked && 'is-disabled')}
            disabled={currentIndex === DIRECTOR_STEPS.length - 1 || blocked}
            onClick={() => go(1)}
          >
            下一步 <ChevronRight size={16} aria-hidden />
          </button>
        </footer>
      </div>
    </AppShell>
  )
}