import React, { useEffect, useState } from 'react'
import { api, subscribe } from '../api.js'

const NAMES = ['', 'ingest', 'qc_layers', 'classification', 'analytics', 'forecast', 'risk_alerts', 'rag', 'translation', 'tickets_push']

// Live pipeline timeline: real start offset + duration (s) per stage, from the WebSocket stream; on mount it
// loads the most recent run from /pipeline/last so a late-joining client still sees real timings.
export default function PipelineTimeline({ onDone }) {
  const [run, setRun] = useState(null)
  const [steps, setSteps] = useState({})
  const [total, setTotal] = useState(null)
  const [summary, setSummary] = useState({})
  const apply = (ev) => {
    setSteps((s) => ({ ...s, [ev.step]: { ...(s[ev.step] || {}), ...ev, start: ev.status === 'start' ? ev.elapsed_s : (s[ev.step]?.start ?? ev.elapsed_s - (ev.duration_s || 0)) } }))
    if (ev.summary) setSummary((x) => ({ ...x, [ev.step]: ev.summary }))
  }
  useEffect(() => {
    api('/pipeline/last').then((lr) => {
      if (!lr?.run_id) return
      setRun(lr.run_id); Object.values(lr.steps || {}).forEach(apply); if (lr.done) setTotal(lr.total_s)
    }).catch(() => {})
    return subscribe((ev) => {
      if (ev.type === 'pipeline_step') {
        setRun((r) => { if (r !== ev.run_id) { setSteps({}); setTotal(null); setSummary({}) } return ev.run_id })
        apply(ev)
      }
      if (ev.type === 'pipeline_done') { setTotal(ev.total_s); onDone && onDone(ev) }
    })
  }, [])
  if (!run) return <div className="empty">No pipeline run yet in this server session. Upload a file to see per-stage timings.</div>
  const span = Math.max(total || 0, ...Object.values(steps).map((s) => s.elapsed_s || 0), 1)
  return (
    <div className="timeline">
      <div className="muted">run <span className="mono">{run}</span> {total != null && <>· total <b>{total.toFixed(1)} s</b> (budget 60 s)</>}</div>
      {NAMES.slice(1).map((n, i) => {
        const s = steps[i + 1]
        const left = s ? (100 * s.start) / span : 0
        const width = s && s.duration_s != null ? Math.max(1, (100 * s.duration_s) / span) : 1
        const sm = summary[i + 1]
        return (
          <div className="step" key={n} title={sm ? JSON.stringify(sm).slice(0, 400) : (s?.error || '')}>
            <span className="muted">{i + 1}</span><span>{n}</span>
            <div className="bar"><span style={{ left: `${left}%`, width: `${width}%`, background: s?.status === 'error' ? 'var(--crit)' : s?.status === 'start' ? 'var(--warn)' : 'var(--accent)' }} /></div>
            <span className={`mono ${s?.status === 'error' ? 'err' : ''}`} style={{ textAlign: 'right' }}>{s ? (s.duration_s != null ? `${s.duration_s.toFixed(2)} s` : '…') : '—'}</span>
          </div>
        )
      })}
    </div>
  )
}
