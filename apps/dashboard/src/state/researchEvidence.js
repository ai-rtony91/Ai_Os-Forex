// Display-only projection. Execution and role authority never come from these records.
export function researchData(envelope) {
  if (envelope?.schema_version !== 'aios.dashboard.v1' || envelope.source !== 'runtime'
    || envelope.mode !== 'LIVE_BLOCKED' || envelope.data?.read_only !== true) return null
  return envelope.data
}

export function filterResearchRows(rows, { search = '', family = '', route = '' } = {}) {
  const query = search.trim().toLowerCase()
  return rows.filter((row) => (!family || row.family === family) && (!route || row.route === route)
    && (!query || [row.candidate_id, row.receipt_id, row.fingerprint, row.family].some((value) => String(value ?? '').toLowerCase().includes(query))))
}

export function researchChange(current, previous) {
  const now = researchData(current)
  const before = researchData(previous)
  if (!now?.evidence_snapshot_id || !before?.evidence_snapshot_id) return 'Baseline unavailable. Changes appear after another saved snapshot is received in this session.'
  const count = now.accepted_market_units
  const oldCount = before.accepted_market_units
  if (!Number.isSafeInteger(count) || !Number.isSafeInteger(oldCount)) return 'Saved evidence changed; comparable receipt counts are unavailable.'
  const delta = count - oldCount
  if (delta < 0) return 'Receipt count decreased. Compare source snapshots before drawing a conclusion.'
  return delta === 0 ? 'No change in recorded accepted-unit count between these snapshots.'
    : `${delta} additional accepted research unit${delta === 1 ? '' : 's'} recorded since the previous snapshot. This is not an edge count.`
}
