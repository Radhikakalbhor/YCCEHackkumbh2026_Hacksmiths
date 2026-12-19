import React from 'react'
import { PROVENANCE_LABELS } from './rainwaterUtils.js'

export default function ProvenanceTag({ type = 'estimated', extra }) {
  const info = PROVENANCE_LABELS[type] || PROVENANCE_LABELS.estimated
  return (
    <span className={`chip prov-tag prov-${type}`} title={info.desc}>
      {info.label}{extra ? ` · ${extra}` : ''}
    </span>
  )
}
