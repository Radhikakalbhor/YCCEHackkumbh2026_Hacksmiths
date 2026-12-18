import React, { useEffect, useState } from 'react'
import { subscribe } from '../api.js'

const NAMES = ['', 'ingest', 'qc_layers', 'classification', 'analytics', 'forecast', 'risk_alerts', 'rag', 'translation', 'tickets_push']

// Live pipeline timeline: each step with start offset + duration (seconds) from the WebSocket stream.
export default function PipelineTimeline({ onDone }) {
  const [run, setRun] = useState(null)
  const [steps, setSteps] = useState({})
  const [total, setTotal] = useState(null)
  useEffect(() => subscribe((ev) => {
    if (ev.type === 'pipeline_step') {
      setRun((r) => { if (r !== ev.run_id) { setSteps({}); setTotal(null) } return ev.run_id })
      setSteps((s) => ({ ...s, [ev.step]: { ...(s[ev.step] || {}), ...ev, start: ev.status === 'start' ? ev.elapsed_s : (s[ev.step]?.start ?? ev.elapsed_s - (ev.duration_s || 0)) } }))
    }
    if (ev.type === 'pipeline_done') { setTotal(ev.total_s); onDone && onDone(ev) }
  }), [])
  const span = Math.max(total || 0, ...Object.values(steps).map((s) => s.elapsed_s || 0), 1)
  return (
    <div className="timeline">
      <div className="muted">run {run || '—'} {total != null && <>· total <b>{total.toFixed(1)} s</b> (budget 60 s)</>}</div>
      {NAMES.slice(1).map((n, i) => {
        const s = steps[i + 1]
        const left = s ? (100 * s.start) / span : 0
        const width = s && s.duration_s != null ? Math.max(1, (100 * s.duration_s) / span) : 1
        return (
          <div className="step" key={n}>
            <span>{i + 1}</span><span>{n}</span>
            <div className="bar"><span style={{ left: `${left}%`, width: `${width}%`, background: s?.status === 'error' ? '#d93025' : s?.status === 'start' ? '#fbbc04' : '#1a73e8' }} /></div>
            <span className={s?.status === 'error' ? 'err' : ''}>{s ? (s.duration_s != null ? `${s.duration_s.toFixed(2)} s` : '…') : ''}</span>
          </div>
        )
      })}
    </div>
  )
}
