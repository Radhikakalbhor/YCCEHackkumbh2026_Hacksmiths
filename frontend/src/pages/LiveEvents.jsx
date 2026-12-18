import React, { useEffect, useState } from 'react'

const API = import.meta.env.VITE_API_URL || 'http://localhost:8000'

// Live QC/discriminator event feed from the backend WebSocket (/ws/events).
export default function LiveEvents() {
  const [events, setEvents] = useState([])
  const [status, setStatus] = useState('connecting')

  useEffect(() => {
    const ws = new WebSocket(API.replace(/^http/, 'ws') + '/ws/events')
    ws.onopen = () => setStatus('live')
    ws.onclose = () => setStatus('disconnected')
    ws.onmessage = (m) => {
      const ev = JSON.parse(m.data)
      if (ev.type === 'qc_event') setEvents((p) => [ev, ...p].slice(0, 200))
    }
    return () => ws.close()
  }, [])

  return (
    <main style={{ fontFamily: 'system-ui', padding: 16 }}>
      <h1>NeerSetu — QC events <small>({status})</small></h1>
      <table>
        <thead><tr><th>Station</th><th>Time</th><th>Label</th><th>Status</th><th>Conf.</th></tr></thead>
        <tbody>
          {events.map((e, i) => (
            <tr key={i}>
              <td>{e.station_id}</td><td>{e.ts}</td><td>{e.label}</td>
              <td>{e.provisional ? 'provisional' : 'confirmed'}</td>
              <td>{Number(e.confidence).toFixed(2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  )
}
