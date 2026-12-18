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

export const RISK_COLORS = { Low: '#15803d', Moderate: '#b45309', High: '#c2410c', Critical: '#b91c1c', 'Insufficient data': '#64748b' }
export const RISK_ORDER = ['Critical', 'High', 'Moderate', 'Low', 'Insufficient data']
export const LABEL_COLORS = {
  NORMAL: '#0369a1', TRUE_DEPLETION: '#7c3aed', SENSOR_SPIKE: '#b91c1c', SENSOR_FLATLINE: '#c2410c',
  SENSOR_DRIFT: '#b45309', GAP: '#64748b', OUTLIER: '#b91c1c', SEASONAL_JUMP: '#c2410c', RANGE: '#b91c1c',
}
export const SEASON_COLORS = { pre: '#c2410c', monsoon: '#0f766e', post: '#0369a1', post_rabi: '#7c3aed' }
export const SEASON_LABEL = { pre: 'pre-monsoon', monsoon: 'monsoon', post: 'post-monsoon', post_rabi: 'post-monsoon (rabi)' }
export const fmt = (v, d = 2) => (v == null || Number.isNaN(+v) ? '—' : Number(v).toFixed(d))
export const riskClass = (r) => (r === 'Insufficient data' ? 'Insufficient' : r || 'none')
