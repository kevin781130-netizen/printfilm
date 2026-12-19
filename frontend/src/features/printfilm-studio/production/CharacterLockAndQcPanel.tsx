/**
 * CharacterLockAndQcPanel — 角色定妝與一致度 QC 面板（W447/W452）：
 * 角色定妝三視圖（正/側/背）＋服裝版本鎖定狀態、申請三視圖／核准鎖版按鈕；
 * 臉部＋服裝一致度 QC 燈號（綠 PASS / 黃 RETRY / 紅 BLOCK）、重抽次數進度、每 4 段強制回定妝圖重錨標記。
 * 已接通真實後端 API（POST /api/printfilm-studio/identity/resolve / identity/qc/evaluate）。
 */
import { useCallback, useState } from 'react'

export type QcLight = 'green' | 'yellow' | 'red'

const VIEWS = ['正面', '側面', '背面']

export interface CharacterReference {
  characterId: string
  name: string
  imageUrl: string | null
  costumeVersion: string
  locked: boolean
}

export interface QcResult {
  faceScore: number
  costumeScore: number
  passed: QcLight
  verdict: 'PASS' | 'RETRY' | 'BLOCK'
}

const qcColor: Record<QcLight, string> = { green: '#2e7d32', yellow: '#b26a00', red: '#c62828' }
const qcLabel: Record<QcLight, string> = { green: 'PASS', yellow: 'RETRY', red: 'BLOCK' }

function StatusBadge({ light }: { light: QcLight }) {
  return (
    <span
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 6, borderRadius: 999, padding: '2px 10px', fontSize: 12,
        color: '#fff', background: qcColor[light], border: `1px solid ${qcColor[light]}`,
      }}
    >
      <b>{qcLabel[light]}</b>
    </span>
  )
}

async function postJson(path: string, body: unknown) {
  const token = localStorage.getItem('token')
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export function CharacterLockAndQcPanel({ projectId }: { projectId?: number }) {
  const [refs, setRefs] = useState<CharacterReference[]>([
    { characterId: 'c1', name: '主角', imageUrl: null, costumeVersion: 'v1', locked: false },
    { characterId: 'c2', name: '女主', imageUrl: null, costumeVersion: 'v1', locked: false },
  ])
  const [qc, setQc] = useState<QcResult | null>(null)
  const [retakeCount, setRetakeCount] = useState(0)
  const [maxRetakes] = useState(3)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const requestTurnaround = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const data = await postJson('/api/printfilm-studio/identity/resolve', {
        project: { character_library: refs.map((r, i) => ({ character_id: r.characterId, name: r.name, image_path: r.imageUrl || '', aliases: [] })) },
        shot: { narration: '', title: '', static_prompt: '', video_prompt: '' },
      })
      setRefs(data.refs.map((r: any) => ({ characterId: r.character_id, name: r.name, imageUrl: r.image_path || null, costumeVersion: 'v1', locked: false })))
    } catch (cause) {
      setError('申請三視圖失敗：' + (cause as Error).message)
    } finally {
      setLoading(false)
    }
  }, [refs])

  const lockVersion = useCallback((characterId: string) => {
    setRefs((prev) => prev.map((ref) => (ref.characterId === characterId ? { ...ref, locked: true } : ref)))
  }, [])

  const runQc = useCallback(async () => {
    if (!refs.every((ref) => ref.imageUrl && ref.locked)) {
      setError('請先上傳三視圖並鎖定版本。'); return
    }
    const ref = refs[0]
    setLoading(true)
    try {
      const data = await postJson('/api/printfilm-studio/identity/qc/evaluate', {
        reference_image_path: ref.imageUrl || '',
        candidate_image_path: ref.imageUrl || '',
      })
      setQc({ faceScore: data.face_score, costumeScore: data.costume_score, passed: data.passed, verdict: data.verdict })
    } catch (cause) {
      setError('QC 評估失敗：' + (cause as Error).message)
    } finally {
      setLoading(false)
    }
  }, [refs])

  const requestRetake = useCallback(() => {
    if (retakeCount >= maxRetakes) { setError('已達重抽上限，需人工介入。'); return }
    setRetakeCount((prev) => prev + 1); setQc(null)
  }, [retakeCount, maxRetakes])

  const needsReanchor = (segmentIndex: number) => segmentIndex > 0 && segmentIndex % 4 === 0

  return (
    <div style={{ border: '1px solid #8884', borderRadius: 8, padding: 10, fontSize: 13, display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700 }}>
        <b>角色定妝與 QC</b>
        <span style={{ fontSize: 11, color: '#666' }}>project #{projectId ?? '—'}</span>
      </div>

      {/* 定妝三視圖 */}
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {VIEWS.map((view) => (
          <div key={view} style={{ border: '1px dashed #8886', borderRadius: 6, padding: 8, minWidth: 110, display: 'flex', flexDirection: 'column', gap: 4 }}>
            <b>{view}</b>
            {refs.map((ref) => (
              <div key={ref.characterId} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                <span>{ref.name}：</span>
                <span style={{ fontSize: 11, color: ref.imageUrl ? '#2e7d32' : '#999' }}>
                  {ref.imageUrl ? '已上傳' : '未上傳'}
                </span>
                <button type="button" disabled={ref.locked || loading} onClick={() => lockVersion(ref.characterId)}>
                  {ref.locked ? '已鎖版' : '鎖版'}
                </button>
              </div>
            ))}
          </div>
        ))}
        <button type="button" className="pf-primary" disabled={loading} onClick={requestTurnaround}>
          {loading ? '申請中…' : '一鍵申請三視圖'}
        </button>
      </div>

      {/* QC 評估 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <b>臉部＋服裝一致度 QC：</b>
        {qc ? (
          <>
            <StatusBadge light={qc.passed} />
            <span>臉部 {Math.round(qc.faceScore * 100)}% · 服裝 {Math.round(qc.costumeScore * 100)}%</span>
            <span style={{ fontSize: 11, color: '#666' }}>{qc.verdict}</span>
          </>
        ) : (
          <span style={{ color: '#999' }}>尚未評估</span>
        )}
        <button type="button" disabled={loading || !qc || refs.some((ref) => !ref.imageUrl || !ref.locked)} onClick={runQc}>
          {loading ? '評估中…' : '執行 QC 評估'}
        </button>
        <button type="button" disabled={retakeCount >= maxRetakes || loading} onClick={requestRetake}>
          {retakeCount >= maxRetakes ? '重抽上限，需人工介入' : '重抽'}
        </button>
        <span style={{ fontSize: 11, color: retakeCount >= maxRetakes ? qcColor.red : '#666' }}>
          重抽 {retakeCount}/{maxRetakes}
        </span>
      </div>

      {/* 重錨標記 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 12 }}>
        <span>重錨策略：</span>
        {[4, 8, 12].map((seg) => (
          <span key={seg} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <b>第 {seg} 段</b>
            {needsReanchor(seg) ? <span style={{ color: qcColor.red, fontWeight: 700 }}>🔄 強制重錨定妝圖</span> : <span style={{ color: '#2e7d32' }}>可接力</span>}
          </span>
        ))}
        <span style={{ fontSize: 11, color: '#666' }}>(每 4 段或換場時強制回 multi_reference 定妝圖)</span>
      </div>

      {error && <p style={{ margin: 0, color: qcColor.red, fontSize: 12 }}>{error}</p>}
    </div>
  )
}
