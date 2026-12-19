import React, { useEffect, useState } from 'react'
import { api } from '../api.js'

const SUGGESTIONS = [
  'What is the groundwater status and 1-month forecast for Achalpur_1?',
  'What is the groundwater summary for Amravati district?',
  'Are there any anomalies or alerts at AALEGAON?',
  'Is rainfall or weather data available for Nagpur?',
  'What groundwater recharge steps are recommended?',
]

export default function GroundwaterAssistant({ lang = 'en', selectedStation }) {
  const [chatLang, setChatLang] = useState(lang === 'hi' ? 'hi' : 'en')
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [messages, setMessages] = useState([
    {
      role: 'assistant',
      text: 'Hello! Ask me about any groundwater station, district risk, 7-day / 1-month / 6-month forecasts, sensor anomalies, alerts, or water conservation.',
      sources: [],
    },
  ])

  useEffect(() => {
    if (lang === 'hi' || lang === 'en') setChatLang(lang)
  }, [lang])

  const send = async (text) => {
    const q = (text ?? input).trim()
    if (!q || busy) return
    setErr('')
    setInput('')
    setMessages((m) => [...m, { role: 'user', text: q }])
    setBusy(true)
    try {
      const r = await api('/assistant/ask', { method: 'POST', body: { question: q, lang: chatLang } })
      setMessages((m) => [
        ...m,
        {
          role: 'assistant',
          text: r.answer,
          station: r.station_id,
          district: r.district,
          dateRange: r.date_range,
          sources: r.sources || [],
          refused: !!r.refused,
        },
      ])
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="card" aria-label="Ask NeerSetu Groundwater Assistant">
      <div className="card-head">
        <h2>Ask NeerSetu – Your Groundwater Assistant</h2>
        <span className="sp" />
        <label className="row" style={{ fontSize: 12 }}>
          <span className="muted">Language</span>
          <select value={chatLang} onChange={(e) => setChatLang(e.target.value)} aria-label="Chatbot language">
            <option value="en">English</option>
            <option value="hi">हिन्दी (Hindi)</option>
            <option value="cg">छत्तीसगढ़ी (Chhattisgarhi)</option>
          </select>
        </label>
      </div>

      <div className="row" style={{ marginBottom: 10, gap: 6, flexWrap: 'wrap' }}>
        {selectedStation && (
          <button type="button" onClick={() => send(`What is the status and forecast for ${selectedStation}?`)}>
            Ask about {selectedStation}
          </button>
        )}
        {SUGGESTIONS.map((s) => (
          <button key={s} type="button" style={{ fontSize: 12 }} onClick={() => send(s)} disabled={busy}>
            {s}
          </button>
        ))}
      </div>

      <div
        style={{
          maxHeight: 320,
          overflowY: 'auto',
          display: 'grid',
          gap: 8,
          padding: 10,
          borderRadius: 6,
          background: 'var(--surface-2)',
          border: '1px solid var(--border-soft)',
          marginBottom: 10,
        }}
      >
        {messages.map((m, i) => (
          <div
            key={i}
            style={{
              padding: '8px 10px',
              borderRadius: 6,
              background: m.role === 'user' ? 'var(--info-bg)' : 'var(--surface)',
              border: '1px solid var(--border-soft)',
              justifySelf: m.role === 'user' ? 'end' : 'stretch',
              maxWidth: m.role === 'user' ? '85%' : '100%',
              whiteSpace: 'pre-wrap',
            }}
          >
            <div style={{ fontSize: 11, color: 'var(--muted)', marginBottom: 2 }}>
              {m.role === 'user' ? 'You' : 'NeerSetu Assistant'}
              {m.station && <> · <span className="mono">{m.station}</span></>}
              {m.dateRange && <> · {m.dateRange}</>}
            </div>
            <div>{m.text}</div>
            {m.sources?.length > 0 && (
              <div className="row" style={{ marginTop: 6, gap: 4 }}>
                {m.sources.map((src) => (
                  <span key={src} className="chip">{src}</span>
                ))}
              </div>
            )}
          </div>
        ))}
        {busy && <div className="muted">Checking Supabase records…</div>}
      </div>

      {err && <p className="err" role="alert">{err}</p>}

      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault()
          send()
        }}
      >
        <input
          style={{ flex: 1, minWidth: 220 }}
          placeholder="Ask about a station, district, forecast, rainfall, or alerts…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={busy}
          aria-label="Ask NeerSetu question"
        />
        <button className="primary" type="submit" disabled={busy || !input.trim()}>
          {busy ? 'Sending…' : 'Send'}
        </button>
      </form>
    </div>
  )
}
