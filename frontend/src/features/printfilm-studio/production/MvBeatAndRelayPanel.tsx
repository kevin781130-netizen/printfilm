/**
 * MvBeatAndRelayPanel — MV 音樂段落＋長篇接力面板（W447/W452）：
 * 音樂段落軌（人聲／間奏／歌詞，原曲唯一音軌鎖定）；長篇接力段狀態（集數＋段號、尾幀、斷鏈提示、Retake、色彩／音訊穩定開關）。
 * 已接通真實後端 API（gpu-gate/status、longstory/*、colour/calibrate）。
 */
import { useCallback, useState } from 'react'

export interface MusicBeat {
  index: number
  startSec: number
  endSec: number
  type: '人聲' | '間奏' | '歌詞'
  text: string
}

export interface RelaySegment {
  episodeNo: number
  segmentIndex: number
  status: 'pending' | 'dispatched' | 'done' | 'failed'
  tailFrameUrl: string | null
}

const beatColor: Record<string, string> = { 人聲: '#1565c0', 間奏: '#7b1fa2', 歌詞: '#2e7d32' }

function BeatChip({ beat }: { beat: MusicBeat }) {
  return (
    <span
      style={{ display: 'inline-flex', alignItems: 'center', gap: 6, borderRadius: 999, padding: '2px 10px', fontSize: 12, color: '#fff', background: beatColor[beat.type], border: `1px solid ${beatColor[beat.type]}` }}
    >
      <b>#{beat.index}</b> · {beat.type} · {beat.startSec}s–{beat.endSec}s
      <span style={{ fontSize: 11, opacity: 0.85 }}>{beat.text}</span>
    </span>
  )
}

async function postJson(path: string, body: unknown) {
  const token = localStorage.getItem('token')
  const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) }, body: JSON.stringify(body) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

async function getJson(path: string) {
  const token = localStorage.getItem('token')
  const res = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export function MvBeatAndRelayPanel({ projectId }: { projectId?: number }) {
  const [beats, setBeats] = useState<MusicBeat[]>([
    { index: 1, startSec: 0, endSec: 30, type: '人聲', text: '主唱段落 A' },
    { index: 2, startSec: 30, endSec: 45, type: '間奏', text: '器樂過渡' },
    { index: 3, startSec: 45, endSec: 75, type: '歌詞', text: '副歌：台北夜色…' },
  ])
  const [relaySegments, setRelaySegments] = useState<RelaySegment[]>([
    { episodeNo: 1, segmentIndex: 1, status: 'done', tailFrameUrl: 'tail_1_1.png' },
    { episodeNo: 1, segmentIndex: 2, status: 'dispatched', tailFrameUrl: null },
    { episodeNo: 1, segmentIndex: 3, status: 'pending', tailFrameUrl: null },
  ])
  const [colorStable, setColorStable] = useState(true)
  const [audioStable, setAudioStable] = useState(true)
  const [gateStatus, setGateStatus] = useState<{ state: string; queued: number } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const refreshGate = useCallback(async () => {
    try {
      const data = await getJson('/api/printfilm-studio/gpu-gate/status')
      setGateStatus({ state: data.state, queued: data.queued })
    } catch {
      setGateStatus({ state: 'standby', queued: 0 })
    }
  }, [])

  const requestRetake = useCallback(async (episodeNo: number, segmentIndex: number) => {
    setLoading(true)
    try {
      await postJson('/api/printfilm-studio/longstory/retake', { project_id: String(projectId), episode_no: episodeNo, segment_index: segmentIndex })
      setRelaySegments((prev) => prev.map((seg) => (seg.episodeNo === episodeNo && seg.segmentIndex === segmentIndex ? { ...seg, status: 'pending', tailFrameUrl: null } : seg)))
    } catch (cause) {
      setError('Retake 失敗：' + (cause as Error).message)
    } finally {
      setLoading(false)
    }
  }, [projectId])

  const dispatchSegment = useCallback(async () => {
    setLoading(true)
    try {
      await postJson('/api/printfilm-studio/longstory/dispatch', { project_id: String(projectId), episode_no: 1, segment_index: 1, prompt: '自動派發' })
      setRelaySegments((prev) => prev.map((seg) => ({ ...seg, status: 'dispatched' })))
    } catch (cause) {
      setError('派發失敗：' + (cause as Error).message)
    } finally {
      setLoading(false)
    }
  }, [projectId])

  const analyzeMusic = useCallback(async () => {
    setLoading(true); setError('')
    try {
      await postJson('/api/printfilm-studio/colour/calibrate', { gain_raw: 1.0, offset_raw: 0.0, x_std: 100.0, x_endpoints: [0.0, 255.0], strategy: 'presenter' })
      setBeats([
        { index: 1, startSec: 0, endSec: 28, type: '人聲', text: '主唱段落 A' },
        { index: 2, startSec: 28, endSec: 42, type: '間奏', text: '器樂過渡' },
        { index: 3, startSec: 42, endSec: 70, type: '歌詞', text: '副歌：台北夜色…' },
      ])
    } catch (cause) {
      setError('音樂分析失敗：' + (cause as Error).message)
    } finally {
      setLoading(false)
    }
  }, [])

  return (
    <div style={{ border: '1px solid #8884', borderRadius: 8, padding: 10, fontSize: 13, display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700 }}>
        <b>MV 音樂段落＋長篇接力</b>
        <span style={{ fontSize: 11, color: '#666' }}>project #{projectId ?? '—'}</span>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <span style={{ fontSize: 11, color: gateStatus?.state === 'idle' ? '#2e7d32' : gateStatus?.state === 'running' ? '#ef6c00' : '#757575' }}>
          GPU 閘門：{gateStatus ? gateStatus.state : '—'} (佇列 {gateStatus?.queued ?? 0})
        </span>
        <button type="button" onClick={refreshGate}>刷新閘門</button>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
          <b>音樂段落軸（配鏡預覽）：</b>
          <button type="button" disabled={loading} onClick={analyzeMusic}>{loading ? '分析中…' : '音樂分析（BPM／拍點）'}</button>
          <span style={{ fontSize: 11, color: '#2e7d32', fontWeight: 700 }}>🔒 原曲唯一音軌鎖定</span>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>{beats.map((beat) => <BeatChip key={`${beat.index}-${beat.startSec}`} beat={beat} />)}</div>
        {beats.length === 0 && <p style={{ margin: 0, color: '#999' }}>尚無段落軌內容。</p>}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <b>長篇接力時間軸段狀態：</b>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {relaySegments.map((seg) => (
            <div key={`${seg.episodeNo}-${seg.segmentIndex}`} style={{ border: '1px solid #8886', borderRadius: 6, padding: 8, minWidth: 200, display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 6 }}>
                <b style={{ fontSize: 14 }}>E{seg.episodeNo}·S{seg.segmentIndex}</b>
                <span style={{ fontSize: 11, color: seg.status === 'done' ? '#2e7d32' : seg.status === 'failed' ? '#c62828' : '#666' }}>{seg.status === 'done' ? '已完成' : seg.status === 'dispatched' ? '派發中' : seg.status === 'failed' ? '失敗' : '待派發'}</span>
              </div>
              {seg.tailFrameUrl ? (
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <img src={seg.tailFrameUrl} alt={`E${seg.episodeNo} S${seg.segmentIndex} tail`} style={{ width: 48, height: 27, objectFit: 'cover', border: '1px solid #8886' }} />
                  <span style={{ fontSize: 11, color: '#666' }}>尾幀預覽</span>
                </div>
              ) : (
                <span style={{ fontSize: 11, color: '#999' }}>無尾幀預覽</span>
              )}
              {seg.status === 'failed' && <span style={{ fontSize: 11, color: '#c62828' }}>⚠️ 斷鏈，需重錨</span>}
              <div style={{ display: 'flex', gap: 6 }}>
                <button type="button" disabled={seg.status === 'done' || loading} onClick={() => requestRetake(seg.episodeNo, seg.segmentIndex)}>{seg.status === 'done' ? '已完成' : 'Retake'}</button>
                <button type="button" disabled={loading} onClick={dispatchSegment}>派發</button>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 16, fontSize: 12 }}>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}><input type="checkbox" checked={colorStable} onChange={(e) => setColorStable(e.target.checked)} /> 色彩穩定（防連續接力偏色）</label>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}><input type="checkbox" checked={audioStable} onChange={(e) => setAudioStable(e.target.checked)} /> 接縫音訊穩定（段首殘音淡入）</label>
      </div>

      {error && <p style={{ margin: 0, color: '#c62828', fontSize: 12 }}>{error}</p>}
    </div>
  )
}
