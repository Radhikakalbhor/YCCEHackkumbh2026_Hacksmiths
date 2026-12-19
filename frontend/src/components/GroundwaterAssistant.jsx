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
      text: 'Ask about a station, district risk, 7-day / 1-month / 6-month forecast, sensor anomaly, alert, or groundwater recharge measure.',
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
        <h2>Ask NeerSetu</h2>
        <span className="muted">Groundwater assistant</span>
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

      <div className="row" style={{ marginBottom: 12, gap: 8, flexWrap: 'wrap' }}>
        {selectedStation && (
          <button type="button" onClick={() => send(`What is the status and forecast for ${selectedStation}?`)}>
            Ask about {selectedStation}
          </button>
        )}
        {SUGGESTIONS.map((s) => (
          <button key={s} type="button" style={{ fontSize: 12, fontWeight: 400 }} onClick={() => send(s)} disabled={busy}>
            {s}
          </button>
        ))}
      </div>

      <div className="chat-log">
        {messages.map((m, i) => (
          <div
            key={i}
            className={`chat-msg${m.role === 'user' ? ' user' : ''}`}
          >
            <div className="chat-meta">
              {m.role === 'user' ? 'You' : 'NeerSetu Assistant'}
              {m.station && <> · <span className="mono">{m.station}</span></>}
              {m.dateRange && <> · {m.dateRange}</>}
            </div>
            <div>{m.text}</div>
            {m.sources?.length > 0 && (
              <div className="row" style={{ marginTop: 8, gap: 4 }}>
                {m.sources.map((src) => (
                  <span key={src} className="chip">{src}</span>
                ))}
              </div>
            )}
          </div>
        ))}
        {busy && <div className="muted">Querying database records…</div>}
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
          placeholder="Ask about a station, forecast, or alert"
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
