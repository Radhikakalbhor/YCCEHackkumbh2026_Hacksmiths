export const API = import.meta.env.VITE_API_URL || 'http://localhost:8000'
export const WS = API.replace(/^http/, 'ws')

let token = localStorage.getItem('ns_token') || ''
export const setToken = (t) => { token = t || ''; t ? localStorage.setItem('ns_token', t) : localStorage.removeItem('ns_token') }

export async function api(path, { method = 'GET', body, form, raw } = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {}
  let payload
  if (form) payload = form
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body) }
  const r = await fetch(API + path, { method, headers, body: payload })
  if (!r.ok) throw new Error(`${r.status}: ${(await r.text()).slice(0, 300)}`)
  return raw ? r : r.json()
}

export async function download(path, filename) {
  const r = await api(path, { raw: true })
  const blob = await r.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  a.click()
  URL.revokeObjectURL(a.href)
}

export function subscribe(onEvent) {
  let ws, closed = false
  const open = () => {
    ws = new WebSocket(WS + '/ws/events')
    ws.onmessage = (m) => onEvent(JSON.parse(m.data))
    ws.onclose = () => { if (!closed) setTimeout(open, 1500) }
  }
  open()
  return () => { closed = true; ws && ws.close() }
}

export const RISK_COLORS = { Low: '#1e8e3e', Moderate: '#f9ab00', High: '#e8710a', Critical: '#d93025' }
export const LABEL_COLORS = {
  NORMAL: '#1a73e8', TRUE_DEPLETION: '#a142f4', SENSOR_SPIKE: '#d93025', SENSOR_FLATLINE: '#e8710a',
  SENSOR_DRIFT: '#f9ab00', GAP: '#9aa0a6',
}
