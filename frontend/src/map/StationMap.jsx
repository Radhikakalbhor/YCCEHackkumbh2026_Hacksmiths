import React, { useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet.markercluster'
import { api, RISK_COLORS } from '../api.js'

// Stations coloured by risk, clustered; layer toggles for risk / rainfall (30 d) / soil.
export default function StationMap({ onSelect, refreshKey }) {
  const el = useRef(null), map = useRef(null), layers = useRef({})
  const [data, setData] = useState([])
  const [show, setShow] = useState({ risk: true, rainfall: false, soil: false })
  const [err, setErr] = useState('')

  useEffect(() => { api('/map').then(setData).catch((e) => setErr(String(e))) }, [refreshKey])

  useEffect(() => {
    if (!map.current) {
      map.current = L.map(el.current, { preferCanvas: true }).setView([21.1, 79.0], 7)
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '© OpenStreetMap', maxZoom: 18,
      }).addTo(map.current)      // tiles need network; markers still render offline
    }
    Object.values(layers.current).forEach((l) => map.current.removeLayer(l))
    layers.current = {}
    const pts = data.filter((d) => d.lat != null && d.lon != null)
    if (show.risk) {
      const cl = L.markerClusterGroup({
        iconCreateFunction: (c) => {
          const order = ['Low', 'Moderate', 'High', 'Critical']
          const worst = c.getAllChildMarkers().reduce((w, m) => Math.max(w, order.indexOf(m.options.risk)), 0)
          return L.divIcon({ html: `<div style="background:${RISK_COLORS[order[worst]]};color:#fff;border-radius:50%;width:30px;height:30px;line-height:30px;text-align:center">${c.getChildCount()}</div>`, className: '' })
        },
      })
      pts.forEach((d) => {
        const m = L.circleMarker([d.lat, d.lon], { radius: 8, color: '#fff', weight: 1, fillOpacity: 0.9, fillColor: RISK_COLORS[d.risk] || '#9aa0a6', risk: d.risk })
        m.bindTooltip(`${d.station_id} · ${d.risk} · ${d.open_alerts} open alert(s)`)
        m.on('click', () => onSelect && onSelect(d.station_id))
        cl.addLayer(m)
      })
      layers.current.risk = cl.addTo(map.current)
    }
    if (show.rainfall) {
      const g = L.layerGroup(pts.filter((d) => d.rain_30d != null).map((d) =>
        L.circle([d.lat, d.lon], { radius: 500 + 20 * d.rain_30d, color: '#1a73e8', weight: 0, fillOpacity: 0.25 })
          .bindTooltip(`${d.station_id}: ${Number(d.rain_30d).toFixed(0)} mm / 30 d`)))
      layers.current.rainfall = g.addTo(map.current)
    }
    if (pts.length && !map.current._fitted) { map.current.fitBounds(L.latLngBounds(pts.map((d) => [d.lat, d.lon])).pad(0.2)); map.current._fitted = true }
  }, [data, show])

  return (
    <div>
      <div style={{ display: 'flex', gap: 12, marginBottom: 6, fontSize: 13 }}>
        {['risk', 'rainfall', 'soil'].map((k) => (
          <label key={k}><input type="checkbox" checked={show[k]} onChange={(e) => setShow({ ...show, [k]: e.target.checked })} /> {k}</label>
        ))}
        {show.soil && <span className="muted">soil layer: no soil data loaded (NBSS layer not available)</span>}
        {Object.entries(RISK_COLORS).map(([k, c]) => <span key={k} className="tag" style={{ background: c }}>{k}</span>)}
      </div>
      {err && <div className="err">{err}</div>}
      <div id="map" ref={el} />
    </div>
  )
}
