import React, { useEffect, useState } from 'react'
import { api } from '../api.js'

// Shown on every dashboard: norms.json values are placeholders until verified against GEC-2015.
export default function NormsNotice() {
  const [n, setN] = useState(null)
  useEffect(() => { api('/norms').then(setN).catch(() => {}) }, [])
  if (n && n.verified) return null
  return (
    <div className="notice">
      <b>Unverified norms:</b> specific-yield and rainfall-infiltration values are placeholders (GEC-2015 report
      unavailable). Recharge figures and the stage of extraction are <b>proxies</b>, not official GEC assessments.
    </div>
  )
}
