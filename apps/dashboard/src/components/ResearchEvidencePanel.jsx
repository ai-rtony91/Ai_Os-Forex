import { useState } from 'react'
import GlassPanel from './GlassPanel.jsx'
import { filterResearchRows, researchChange, researchData } from '../state/researchEvidence.js'
import './ResearchEvidencePanel.css'

const value = (item) => item === null || item === undefined || item === '' ? 'UNKNOWN' : String(item)
const count = (item) => Number.isSafeInteger(item) && item >= 0 ? String(item) : 'UNKNOWN'
const stamp = (item) => typeof item === 'string' && Number.isFinite(Date.parse(item)) ? new Date(item).toISOString() : 'UNKNOWN'

function Sources({ envelope, label }) {
  const data = researchData(envelope)
  const sources = Array.isArray(data?.source_records) ? data.source_records : []
  return <details className="researchSources"><summary>{label} source records ({sources.length})</summary>
    <p>Snapshot fingerprint: <code>{value(data?.evidence_snapshot_id)}</code></p>
    <p>Content hashes identify the files read. They do not independently validate the research results.</p>
    {sources.length ? <ul>{sources.map((source) => <li key={source.record_id}>
      <strong>{value(source.record_id)}</strong><span>Saved: {stamp(source.saved_at)}</span><code>{value(source.sha256)}</code>
    </li>)}</ul> : <p>Source fingerprints are unavailable.</p>}
  </details>
}

export default function ResearchEvidencePanel({ state = {} }) {
  const [search, setSearch] = useState('')
  const [family, setFamily] = useState('')
  const [route, setRoute] = useState('')
  const [selectedId, setSelectedId] = useState(null)
  const status = researchData(state.researchStatus)
  const history = researchData(state.researchHistory)
  const rows = Array.isArray(history?.rows) ? history.rows : []
  const filtered = filterResearchRows(rows, { search, family, route })
  const selected = filtered.find((row) => row.receipt_id === selectedId)
  const families = [...new Set(rows.map((row) => row.family).filter(Boolean))].sort()
  const routes = [...new Set(rows.map((row) => row.route).filter(Boolean))].sort()
  const statusUnavailable = !status
  const historyUnavailable = !history

  return <section className="researchEvidence" aria-labelledby="research-heading">
    <div className="researchHeading"><div><h2 id="research-heading">Research evidence</h2><p>Saved results and rejection reasons. Read-only; no model calls or execution controls.</p></div><span className="researchBadge">READ ONLY</span></div>
    <p className="researchNotice">An accepted unit or HOT label is not a verified trading edge. Saved records do not prove a worker is running.</p>
    <div className="researchSummary">
      <GlassPanel><h3>Recorded progress</h3><dl className="researchFacts">
        <div><dt>Accepted research units</dt><dd>{count(status?.accepted_market_units)}</dd></div>
        <div><dt>Recorded HOT results</dt><dd>{count(status?.hot_recorded_results)}</dd></div>
        <div><dt>Recorded COLD results</dt><dd>{count(status?.cold_exact_results)}</dd></div>
        <div><dt>Independent edge proof</dt><dd>NOT CONNECTED</dd></div>
      </dl></GlassPanel>
      <GlassPanel><h3>Evidence status</h3><dl className="researchFacts">
        <div><dt>Source state</dt><dd>{statusUnavailable ? 'UNAVAILABLE' : value(state.researchStatus.freshness)}</dd></div>
        <div><dt>Checkpoint saved (UTC)</dt><dd>{stamp(status?.last_saved_at)}</dd></div>
        <div><dt>Worker observation</dt><dd>{value(status?.live_worker_state)}</dd></div>
        <div><dt>Recorded stop reason</dt><dd>{value(status?.saved_stop_class)}</dd></div>
      </dl><p>Stop reasons are historical evidence, not instructions or current approval.</p></GlassPanel>
    </div>
    <GlassPanel><h3>What changed?</h3><p>{researchChange(state.researchStatus, state.previousResearchStatus)}</p></GlassPanel>
    {(statusUnavailable || historyUnavailable) && <p role="status" className="researchNotice">{statusUnavailable ? 'Research status unavailable. ' : ''}{historyUnavailable ? 'Research history unavailable. ' : ''}No demonstration data replaces missing evidence. Access may be closed or records may be missing, changing, or invalid.</p>}
    <GlassPanel><h3>Candidate history</h3>
      <div className="researchFilters">
        <label>Search candidate, receipt or fingerprint<input type="search" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
        <label>Mechanism family<select value={family} onChange={(event) => { setFamily(event.target.value); setSelectedId(null) }}><option value="">All families</option>{families.map((item) => <option key={item}>{item}</option>)}</select></label>
        <label>Recorded route<select value={route} onChange={(event) => { setRoute(event.target.value); setSelectedId(null) }}><option value="">All routes</option>{routes.map((item) => <option key={item}>{item}</option>)}</select></label>
      </div>
      <p aria-live="polite">Showing {filtered.length} of {rows.length} loaded records. Total matched by source: {count(history?.total_matched)}. The source returns at most 200 records.</p>
      {filtered.length ? <ul className="researchRows">{filtered.map((row) => <li key={row.receipt_id}>
        <button type="button" aria-pressed={selected?.receipt_id === row.receipt_id} onClick={() => setSelectedId(row.receipt_id)}>
          <strong>{value(row.candidate_id)}</strong><span>{value(row.family)} · {value(row.route)}</span><small>Receipt: {value(row.receipt_id)}</small>
        </button>
      </li>)}</ul> : <p>{historyUnavailable ? 'NO EVIDENCE' : rows.length ? 'No records match these filters.' : 'No research receipts recorded.'}</p>}
      <section className="researchDetail" aria-labelledby="candidate-detail-heading"><h3 id="candidate-detail-heading">Candidate detail</h3>
        {selected ? <><dl className="researchFacts">
          <div><dt>Candidate</dt><dd>{value(selected.candidate_id)}</dd></div><div><dt>Receipt</dt><dd>{value(selected.receipt_id)}</dd></div>
          <div><dt>Recorded route</dt><dd>{value(selected.route)}</dd></div><div><dt>Post-mortem linked</dt><dd>{selected.postmortem_linked ? 'YES' : 'NO'}</dd></div>
          <div><dt>Failed gates</dt><dd>{selected.failed_gates?.length ? selected.failed_gates.join(', ') : 'NONE RECORDED — NOT PROOF OF PASS'}</dd></div>
          <div><dt>Test scope</dt><dd>{value(selected.rejection_scope)}</dd></div><div><dt>Proof state</dt><dd>{value(selected.proof_state)}</dd></div>
          <div><dt>Strategy fingerprint</dt><dd><code>{value(selected.fingerprint)}</code></dd></div><div><dt>Result fingerprint</dt><dd><code>{value(selected.result_hash)}</code></dd></div>
        </dl><p>These fields describe the saved test only. Missing failed gates do not establish acceptance or permission to trade.</p></> : <p>Select a receipt to inspect its saved evidence.</p>}
      </section>
    </GlassPanel>
    <GlassPanel><h3>Source evidence</h3><p>Timestamps below are source file times, not the time this page refreshed.</p>
      <Sources envelope={state.researchStatus} label="Status" /><Sources envelope={state.researchHistory} label="History" />
    </GlassPanel>
  </section>
}
