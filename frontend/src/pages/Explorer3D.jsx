import React, { useEffect, useMemo, useRef, useState } from 'react'
import maplibregl from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import { api, fmt, riskClass, RISK_COLORS, RISK_ORDER, SEASON_LABEL } from '../api.js'
import StationDetail from '../components/StationDetail.jsx'
import { boundsOf, DATA_SOURCES, latestReading, RISK_RANK, sourceOf, splitWells, toGeoJSON } from '../explorer/wells.js'
import demoWells from '../explorer/demo/nagpur_demo_wells.json'

// Key-free sources; every URL is overridable via VITE_* env vars.
const ENV = import.meta.env
const STYLE_URL = ENV.VITE_MAP_STYLE_URL || 'https://tiles.openfreemap.org/styles/liberty'
const STYLE_FALLBACK_URL = ENV.VITE_MAP_STYLE_FALLBACK_URL || 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json'
const TERRAIN_TILES = ENV.VITE_TERRAIN_TILES_URL || 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png'
const TERRAIN_ATTR = ENV.VITE_TERRAIN_ATTRIBUTION || 'Terrain: <a href="https://github.com/tilezen/joerd/blob/master/docs/attribution.md">Mapzen Terrain Tiles (AWS)</a>'
const EXAG = Number(ENV.VITE_TERRAIN_EXAGGERATION) || 1.5
const NAGPUR = [79.0882, 21.1458]          // default view only when no well has coordinates
const BLANK_STYLE = { version: 8, sources: {}, layers: [{ id: 'bg', type: 'background', paint: { 'background-color': '#e2e8f0' } }] }
const QC_OUTLINE = '#a21caf'
const CLUSTER_THRESHOLD = 50               // keep individual wells unclustered for small sets so no severity is hidden

async function fetchOk(url, ms = 6000) {
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), ms)
  try { const r = await fetch(url, { signal: ac.signal }); if (!r.ok) throw new Error(r.status); return r } finally { clearTimeout(t) }
}
async function loadStyle() {
  for (const u of [STYLE_URL, STYLE_FALLBACK_URL]) {
    try { return { style: await (await fetchOk(u)).json(), online: true } } catch { /* try next */ }
  }
  return { style: BLANK_STYLE, online: false }
}
async function terrainReachable() {
  try { await fetchOk(TERRAIN_TILES.replace('{z}', '0').replace('{x}', '0').replace('{y}', '0'), 5000); return true } catch { return false }
}

const riskColorExpr = (prop) => ['match', ['get', prop], ...Object.entries(RISK_RANK).flatMap(([k, r]) => [r, RISK_COLORS[k] || '#64748b']), '#64748b']

function addWellLayers(map, useCluster) {
  map.addSource('wells', {
    type: 'geojson',
    data: toGeoJSON([]),
    cluster: useCluster,
    clusterRadius: 28,
    clusterMaxZoom: 10,
    ...(useCluster ? {
      clusterProperties: {
        maxRank: ['max', ['get', 'rank']],
        anyQc: ['max', ['get', 'qc']],
        nCrit: ['+', ['case', ['==', ['get', 'rank'], 4], 1, 0]],
        nHigh: ['+', ['case', ['==', ['get', 'rank'], 3], 1, 0]],
        nMod: ['+', ['case', ['==', ['get', 'rank'], 2], 1, 0]],
        nLow: ['+', ['case', ['==', ['get', 'rank'], 1], 1, 0]],
        nIns: ['+', ['case', ['==', ['get', 'rank'], 0], 1, 0]],
      },
    } : {}),
  })
  if (useCluster) {
    map.addLayer({
      id: 'clusters', type: 'circle', source: 'wells', filter: ['has', 'point_count'],
      paint: {
        'circle-color': riskColorExpr('maxRank'), 'circle-opacity': 0.9,
        'circle-radius': ['step', ['get', 'point_count'], 14, 20, 18, 100, 24, 500, 30],
        'circle-stroke-width': ['case', ['==', ['get', 'anyQc'], 1], 3, 1.5],
        'circle-stroke-color': ['case', ['==', ['get', 'anyQc'], 1], QC_OUTLINE, '#ffffff'],
      },
    })
  }
  map.addLayer({
    id: 'wells-pt', type: 'circle', source: 'wells',
    ...(useCluster ? { filter: ['!', ['has', 'point_count']] } : {}),
    paint: {
      'circle-color': riskColorExpr('rank'),
      'circle-radius': 8,
      'circle-opacity': 0.95,
      'circle-stroke-width': ['case', ['==', ['get', 'qc'], 1], 3, 1.5],
      'circle-stroke-color': ['case', ['==', ['get', 'qc'], 1], QC_OUTLINE, '#ffffff'],
    },
  })
  map.addLayer({
    id: 'wells-sim-ring', type: 'circle', source: 'wells',
    filter: useCluster ? ['all', ['!', ['has', 'point_count']], ['==', ['get', 'sim'], 1]] : ['==', ['get', 'sim'], 1],
    paint: {
      'circle-color': 'rgba(0,0,0,0)',
      'circle-radius': 12,
      'circle-stroke-width': 2,
      'circle-stroke-color': '#0f172a',
    },
  })
}

function enableTerrain(map) {
  const dem = { type: 'raster-dem', tiles: [TERRAIN_TILES], encoding: 'terrarium', tileSize: 256, maxzoom: 15, attribution: TERRAIN_ATTR }
  map.addSource('terrain-dem', dem)
  map.addSource('hillshade-dem', { ...dem, attribution: undefined })
  const firstSymbol = map.getStyle().layers.find((l) => l.type === 'symbol')?.id
  map.addLayer({ id: 'hillshade', type: 'hillshade', source: 'hillshade-dem', paint: { 'hillshade-exaggeration': 0.35 } }, firstSymbol)
  map.setTerrain({ source: 'terrain-dem', exaggeration: EXAG })
  if (map.setSky) map.setSky({ 'sky-color': '#7dd3fc', 'horizon-color': '#e0f2fe', 'sky-horizon-blend': 0.6, 'horizon-fog-blend': 0.6, 'fog-color': '#e2e8f0' })
}

function disableTerrain(map) {
  try { map.setTerrain(null) } catch { /* already off */ }
  if (map.getLayer('hillshade')) map.removeLayer('hillshade')
  map.easeTo({ pitch: 0, duration: 0 })
}

function syncWellMarkers(map, wells, markersRef, onSelect) {
  markersRef.current.forEach((m) => m.remove())
  markersRef.current = []
  if (!map || wells.length > CLUSTER_THRESHOLD) return
  for (const w of wells) {
    const isSim = sourceOf(w) === 'SIMULATED'
    const tag = document.createElement('button')
    tag.type = 'button'
    tag.className = `badge explorer-tag ${riskClass(w.risk)}${isSim ? ' sim-badge' : ''}`
    tag.textContent = isSim ? `SIM · ${w.risk}` : w.risk
    tag.title = `${w.station_id} · ${sourceOf(w)} · ${w.risk} · ${w.open_alerts ?? 0} open alert(s)`
    tag.addEventListener('click', (e) => { e.stopPropagation(); onSelect(w.station_id) })
    const mk = new maplibregl.Marker({ element: tag, anchor: 'bottom' }).setLngLat([w.lon, w.lat]).addTo(map)
    markersRef.current.push(mk)
  }
}

export default function Explorer3D() {
  const el = useRef(null), mapRef = useRef(null), markersRef = useRef([]), popupRef = useRef(null)
  const [actualStations, setActualStations] = useState(null), [err, setErr] = useState('')
  const [ready, setReady] = useState(false), [notice, setNotice] = useState('')
  const [riskOn, setRiskOn] = useState(() => new Set(RISK_ORDER))
  const [sourceFilter, setSourceFilter] = useState('ALL')
  const [judgeBusy, setJudgeBusy] = useState(false)
  const [sel, setSel] = useState(null), [detail, setDetail] = useState(null)

  const reloadActual = () => api('/map').then((rows) => setActualStations(rows.map((r) => ({ ...r, source: 'ACTUAL' })))).catch((e) => setErr(String(e)))
  useEffect(() => { reloadActual() }, [])

  // Keep ACTUAL (DB/Vidarbha) and SIMULATED (demo Nagpur) wells strictly separated by source tag.
  const stations = useMemo(() => {
    if (actualStations === null) return null
    return [...actualStations, ...demoWells]
  }, [actualStations])
  const all = useMemo(() => splitWells(stations || [], null, sourceFilter), [stations, sourceFilter])
  const view = useMemo(() => splitWells(stations || [], riskOn, sourceFilter), [stations, riskOn, sourceFilter])
  const byId = useMemo(() => Object.fromEntries((stations || []).map((s) => [s.station_id, s])), [stations])
  const useCluster = all.plotted.length > CLUSTER_THRESHOLD
  const showSimBanner = sourceFilter !== 'ACTUAL' && (stations || []).some((s) => sourceOf(s) === 'SIMULATED')

  const runJudgeScenario = async () => {
    setJudgeBusy(true); setErr('')
    try {
      await api('/demo/judge_scenario', { method: 'POST' })
      await reloadActual()
    } catch (e) { setErr(String(e)) } finally { setJudgeBusy(false) }
  }

  // Map lifecycle: created once stations are known (initial view depends on them), removed on unmount.
  useEffect(() => {
    if (!stations || !el.current) return
    let cancelled = false, map, ro
    ;(async () => {
      const [{ style, online }, terrainOk] = await Promise.all([loadStyle(), terrainReachable()])
      if (cancelled) return
      const b = boundsOf(all.plotted)
      map = new maplibregl.Map({
        container: el.current, style, center: NAGPUR, zoom: 8, pitch: terrainOk ? 60 : 0, maxPitch: 85,
        attributionControl: { compact: true },
      })
      mapRef.current = map
      popupRef.current = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 12 })
      if (import.meta.env.DEV) window.__nsExplorerMap = map      // dev-only handle for automated UI checks
      map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'top-right')
      map.addControl(new maplibregl.ScaleControl(), 'bottom-left')
      let terrainOn = false
      map.on('error', (e) => {                                 // handled here so nothing reaches the console
        const sid = e?.sourceId || ''
        if ((sid === 'terrain-dem' || sid === 'hillshade-dem') && terrainOn) {
          terrainOn = false; disableTerrain(map); setNotice('3D terrain unavailable (offline)')
        }
      })
      map.on('load', () => {
        if (cancelled) return
        if (terrainOk) { enableTerrain(map); terrainOn = true }
        addWellLayers(map, useCluster)
        if (b) map.fitBounds(b, { padding: 60, maxZoom: 12, duration: 0, pitch: terrainOk ? 60 : 0 })
        if (!terrainOk) setNotice(online ? '3D terrain unavailable (offline)' : '3D terrain unavailable (offline) · basemap unavailable, showing markers only')
        if (useCluster) {
          map.on('click', 'clusters', async (e) => {
            const f = e.features[0]
            const z = await map.getSource('wells').getClusterExpansionZoom(f.properties.cluster_id)
            map.easeTo({ center: f.geometry.coordinates, zoom: z })
          })
          map.on('mousemove', 'clusters', (e) => {
            const p = e.features[0].properties
            const parts = [['Critical', p.nCrit], ['High', p.nHigh], ['Moderate', p.nMod], ['Low', p.nLow], ['Insufficient data', p.nIns]]
              .filter(([, n]) => n > 0).map(([k, n]) => `${k}: ${n}`)
            popupRef.current.setLngLat(e.features[0].geometry.coordinates)
              .setHTML(`<strong>${p.point_count} wells</strong><br/>${parts.join(' · ')}`).addTo(map)
          })
          map.on('mouseleave', 'clusters', () => popupRef.current.remove())
        }
        map.on('click', 'wells-pt', (e) => setSel(e.features[0].properties.id))
        map.on('mousemove', 'wells-pt', (e) => {
          const p = e.features[0].properties
          popupRef.current.setLngLat(e.features[0].geometry.coordinates)
            .setHTML(`<strong>${p.id}</strong> · <span class="chip">${p.source}</span> · ${p.risk} · ${p.alerts ?? 0} open alert(s)`).addTo(map)
        })
        map.on('mouseleave', 'wells-pt', () => popupRef.current.remove())
        for (const l of (useCluster ? ['clusters', 'wells-pt'] : ['wells-pt'])) {
          map.on('mouseenter', l, () => { map.getCanvas().style.cursor = 'pointer' })
          map.on('mouseleave', l, () => { map.getCanvas().style.cursor = '' })
        }
        setReady(true)
      })
      ro = new ResizeObserver(() => map.resize())
      ro.observe(el.current)
    })()
    return () => {
      cancelled = true
      ro?.disconnect()
      markersRef.current.forEach((m) => m.remove())
      markersRef.current = []
      popupRef.current?.remove()
      map?.remove()
      mapRef.current = null
      setReady(false)
    }
  }, [stations]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!ready || !mapRef.current) return
    mapRef.current.getSource('wells')?.setData(toGeoJSON(view.plotted))
    syncWellMarkers(mapRef.current, view.plotted, markersRef, setSel)
  }, [ready, view])

  const toggle = (k) => setRiskOn((s) => { const n = new Set(s); n.has(k) ? n.delete(k) : n.add(k); return n })
  const counts = useMemo(() => all.plotted.reduce((m, w) => ({ ...m, [w.risk]: (m[w.risk] || 0) + 1 }), {}), [all])

  return (
    <div className="explorer">
      <div className="row explorer-bar">
        <span className="row" role="group" aria-label="Data source filter">
          {DATA_SOURCES.map((src) => (
            <button key={src} type="button" className={sourceFilter === src ? 'primary' : ''} onClick={() => setSourceFilter(src)}>
              {src === 'ALL' ? 'All' : src === 'ACTUAL' ? 'Actual' : 'Simulated'}
            </button>
          ))}
        </span>
        {RISK_ORDER.map((k) => (
          <label key={k} className={`badge ${riskClass(k)}`} style={{ opacity: riskOn.has(k) ? 1 : 0.4, cursor: 'pointer' }}>
            <input type="checkbox" checked={riskOn.has(k)} onChange={() => toggle(k)} style={{ marginRight: 4 }} />{k} ({counts[k] || 0})
          </label>))}
        <span className="chip"><span className="qc-dot" /> QC-flagged outline</span>
        <span className="chip sim-badge">SIM · dashed = simulated</span>
        <button type="button" onClick={runJudgeScenario} disabled={judgeBusy}>{judgeBusy ? 'Running judge scenario…' : 'Load judge scenario'}</button>
        <span className="sp" style={{ flex: 1 }} />
        {stations && <span className="muted">{view.plotted.length.toLocaleString()} of {all.plotted.length.toLocaleString()} wells with coordinates shown · {all.missing.length.toLocaleString()} without coordinates</span>}
      </div>
      {showSimBanner && (
        <div className="notice" role="status">
          <b>Demo data (SIMULATED):</b> Nagpur demo wells (dashed outline + <code>SIM</code> badge) use synthetic coordinates and synth/fault series. Real Vidarbha wells remain labeled <code>ACTUAL</code> and are never blended.
        </div>
      )}
      {err && <p className="err">{err}</p>}
      <div className="explorer-stage">
        <div ref={el} className="explorer-map" role="region" aria-label="3D groundwater map" />
        {!stations && !err && <div className="explorer-overlay">Loading stations…</div>}
        {notice && <div className="explorer-notice" role="status">{notice}</div>}
        {stations && all.plotted.length === 0 && (
          <div className="explorer-overlay card" role="status">
            <h2>No wells to plot</h2>
            <p>{all.missing.length.toLocaleString()} well(s) have no latitude/longitude in the source data, so they are not placed on the map.
              Coordinates are never generated or guessed. Supply a station metadata file with lat/lon to enable markers.</p>
          </div>)}
        {stations && all.plotted.length > 0 && view.plotted.length === 0 && (
          <div className="explorer-overlay card" role="status">
            <h2>No severity categories selected</h2>
            <p>Enable one or more severity filters above to display wells on the map.</p>
          </div>)}
        {sel && byId[sel] && <WellPanel st={byId[sel]} onClose={() => setSel(null)} onDetail={() => setDetail(sel)} />}
      </div>
      {detail && (
        <div className="explorer-modal" role="dialog" aria-modal="true" aria-label="Station detail" onClick={(e) => e.target === e.currentTarget && setDetail(null)}>
          <div className="explorer-modal-body">
            <div className="row" style={{ justifyContent: 'flex-end' }}><button onClick={() => setDetail(null)}>Close</button></div>
            <StationDetail stationId={detail} />
          </div>
        </div>)}
    </div>
  )
}

const NA = <span className="muted">Data unavailable</span>

function WellPanel({ st, onClose, onDetail }) {
  const isSim = sourceOf(st) === 'SIMULATED'
  const [series, setSeries] = useState(null), [an, setAn] = useState(null), [err, setErr] = useState('')
  useEffect(() => {
    setSeries(null); setAn(null); setErr('')
    if (isSim) return
    const id = encodeURIComponent(st.station_id)
    Promise.all([api(`/stations/${id}/series`), api(`/stations/${id}/analytics`)])
      .then(([s, a]) => { setSeries(s); setAn(a) }).catch((e) => setErr(String(e)))
  }, [st.station_id, isSim])
  const last = isSim ? null : latestReading(series)
  const a = an?.analytics, meta = an?.station?.meta || {}
  const seasonal = !isSim && (series?.resolution || st.resolution) === 'seasonal'
  const risk = isSim ? st.risk : (a?.risk?.level || a?.risk || st.risk)
  const period = isSim
    ? (st.last_observation ? String(st.last_observation).replace('T', ' ').slice(0, 16) : null)
    : (last ? (last.period.ts ? String(last.period.ts).replace('T', ' ').slice(0, 16) : `${SEASON_LABEL[last.period.season] || last.period.season} ${last.period.year}`) : null)
  const latestDepth = isSim ? st.latest_depth_m : last?.depth
  const latestQc = isSim ? st.qc_status : last?.label
  return (
    <aside className="explorer-panel card" aria-label="Well information">
      <div className="card-head">
        <h2 className="mono" style={{ fontSize: 14, wordBreak: 'break-all' }}>{st.station_id}</h2>
        <span className={`chip ${isSim ? 'sim-badge' : ''}`}>{sourceOf(st)}</span>
        <span className="sp" /><button onClick={onClose} aria-label="Close panel">×</button>
      </div>
      {err && <p className="err">{err}</p>}
      {!isSim && !series && !err && <p className="muted">Loading…</p>}
      <dl className="kv">
        <dt>source</dt><dd><span className={`chip ${isSim ? 'sim-badge' : ''}`}>{sourceOf(st)}</span></dd>
        <dt>location</dt><dd>{Number(st.lat).toFixed(4)}, {Number(st.lon).toFixed(4)} {isSim && <span className="muted">(simulated location)</span>}</dd>
        <dt>name</dt><dd>{st.name || NA}</dd>
        <dt>block</dt><dd>{meta.block || NA}</dd>
        <dt>district</dt><dd>{st.district || NA}</dd>
        <dt>resolution</dt><dd><span className="chip">{seasonal ? 'seasonal' : 'live'}</span></dd>
        <dt>latest reading</dt><dd>{latestDepth != null ? <>{fmt(latestDepth)} m {latestDepth < 0 ? '(telemetry)' : 'bgl'} {period && <span className="muted">· {period}</span>}</> : NA}</dd>
        <dt>risk class</dt><dd>{risk ? <span className={`badge ${riskClass(risk)}`}>{risk}</span> : NA}</dd>
        <dt>QC (latest)</dt><dd>{latestQc ? <>{latestQc}{last?.reason ? <span className="muted"> · {last.reason}</span> : null}</> : NA}</dd>
        <dt>QC flags</dt><dd>{st.qc_flags ?? 0}</dd>
        {seasonal ? <>
          <dt>slope (pre)</dt><dd>{a?.slopes?.pre?.slope_m_per_yr != null ? `${fmt(a.slopes.pre.slope_m_per_yr, 3)} m/yr` : NA}</dd>
          <dt>slope (post)</dt><dd>{a?.slopes?.post?.slope_m_per_yr != null ? `${fmt(a.slopes.post.slope_m_per_yr, 3)} m/yr` : NA}</dd>
        </> : <>
          <dt>30-day slope</dt><dd>{(isSim ? st.slope_30d_m_per_day : a?.slope_30d_m_per_day) != null ? `${fmt((isSim ? st.slope_30d_m_per_day : a.slope_30d_m_per_day) * 100, 2)} cm/day` : NA}</dd>
          <dt>annual trend</dt><dd>{(isSim ? st.trend_m_per_year : a?.trend_m_per_year) != null ? `${fmt(isSim ? st.trend_m_per_year : a.trend_m_per_year, 3)} m/yr` : NA}</dd>
        </>}
      </dl>
      {isSim && st.risk_reasons && (
        <ul className="reasons" style={{ marginTop: 8 }}>{st.risk_reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
      )}
      {!isSim && <div className="row" style={{ marginTop: 8 }}><button className="primary" onClick={onDetail}>Open station detail</button></div>}
    </aside>
  )
}
