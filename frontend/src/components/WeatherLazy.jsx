import React, { lazy, Suspense } from 'react'

// Weather panels load in their own chunk and fetch independently, so they never delay the dashboard.
const load = (name) => lazy(() => import('./Weather.jsx').then((m) => ({ default: m[name] })))
const L = { WeatherSummaryCard: load('WeatherSummaryCard'), WeatherAnalytics: load('WeatherAnalytics'),
  WeatherEvidence: load('WeatherEvidence'), WeatherSkill: load('WeatherSkill') }
const wrap = (C, fallback) => (props) => <Suspense fallback={fallback}><C {...props} /></Suspense>

export const WeatherSummaryCard = wrap(L.WeatherSummaryCard, <div className="card"><p className="muted">Loading weather…</p></div>)
export const WeatherAnalytics = wrap(L.WeatherAnalytics, <div className="card"><p className="muted">Loading weather analytics…</p></div>)
export const WeatherEvidence = wrap(L.WeatherEvidence, <p className="muted">Loading weather evidence…</p>)
export const WeatherSkill = wrap(L.WeatherSkill, <p className="muted">Loading skill…</p>)
