import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createHash } from 'node:crypto'
import test from 'node:test'
import { readResearchStatus, readResearchHistory } from '../server/dashboardReadModel.js'
import { researchData, researchChange, filterResearchRows } from '../src/state/researchEvidence.js'
import { dashboardReducer, initialDashboardState } from '../src/state/dashboardReducer.js'

function savedResearch(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'aios-research-test-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  const dashboard = path.join(root, 'apps/dashboard')
  fs.mkdirSync(dashboard, { recursive: true })
  const records = path.join(root, '.aios/staging/forex_edge_master_tournament_v1/outcome_campaign_v3/research_binding_s6')
  fs.mkdirSync(records, { recursive: true })
  const receipt = { kind: 'ACCEPTED_MARKET_UNIT', receipt_id: 'test-unit-1', spec_sha256: 'b'.repeat(64), output_hash: 'a'.repeat(64), new_configurations: 2, physical_calls: 3, heat_projection: 'COLD_EXACT_TEST' }
  const files = {
    'STATUS_CHECKPOINT.json': JSON.stringify({ updated_utc: '2026-10-01T12:00:00Z', actual_executor: 'STOPPED', stop_class: 'OWNER_ACTION_REQUIRED' }),
    'RESULT_RECEIPTS.jsonl': JSON.stringify(receipt),
    'POSTMORTEMS.jsonl': JSON.stringify({ kind: 'MARKET_POSTMORTEM', spec_sha256: receipt.spec_sha256, result_hash: receipt.output_hash, candidate_id: 'carry-test', must_not_repeat: { mechanism_fingerprint: 'CARRY' }, failed_gates: ['after_cost'] }),
    'HOT_COLD_UPDATE_RECEIPT.json': JSON.stringify({ local_price_decisions: [{ receipt_id: receipt.receipt_id, spec_sha256: receipt.spec_sha256, result_sha256: receipt.output_hash, decision: receipt.heat_projection }] }),
  }
  for (const [name, content] of Object.entries(files)) {
    fs.writeFileSync(path.join(records, name), content)
    fs.utimesSync(path.join(records, name), new Date('2026-10-01T12:00:00Z'), new Date('2026-10-01T12:00:00Z'))
  }
  return { root, dashboard, records, files }
}

test('evidence readers return exact file hashes without changing source records', (t) => {
  const fixture = savedResearch(t)
  const status = readResearchStatus(fixture.dashboard, new Date('2026-10-01T12:00:30Z'))
  const history = readResearchHistory(fixture.dashboard)
  assert.equal(status.data.accepted_market_units, 1)
  assert.equal(history.data.rows[0].candidate_id, 'carry-test')
  assert.equal(history.as_of, '2026-10-01T12:00:00.000Z')
  for (const output of [status, history]) {
    assert.match(output.data.evidence_snapshot_id, /^[a-f0-9]{64}$/)
    for (const source of output.data.source_records) {
      assert.equal(source.sha256, createHash('sha256').update(fixture.files[source.record_id]).digest('hex'))
      assert.equal(source.saved_at, '2026-10-01T12:00:00.000Z')
    }
    assert.equal(output.data.read_only, true)
    assert.doesNotMatch(JSON.stringify(output), /aios-research-test-|filePath|\.aios\//)
  }
  assert.equal(readResearchHistory(fixture.dashboard).data.evidence_snapshot_id, history.data.evidence_snapshot_id)
  for (const [name, content] of Object.entries(fixture.files)) assert.equal(fs.readFileSync(path.join(fixture.records, name), 'utf8'), content)
})

test('conflicting records, invalid input, and redirected sources never become displayable history', (t) => {
  const fixture = savedResearch(t)
  assert.equal(readResearchHistory(fixture.dashboard, { fingerprint: '../../private' }).source, 'unavailable')
  fs.appendFileSync(path.join(fixture.records, 'RESULT_RECEIPTS.jsonl'), '\n' + fixture.files['RESULT_RECEIPTS.jsonl'].replace('COLD_EXACT_TEST', 'HOT'))
  assert.equal(readResearchHistory(fixture.dashboard).source, 'unavailable')
  fs.writeFileSync(path.join(fixture.records, 'RESULT_RECEIPTS.jsonl'), fixture.files['RESULT_RECEIPTS.jsonl'])
  fs.renameSync(path.join(fixture.records, 'POSTMORTEMS.jsonl'), path.join(fixture.root, 'outside.jsonl'))
  fs.symlinkSync(path.join(fixture.root, 'outside.jsonl'), path.join(fixture.records, 'POSTMORTEMS.jsonl'))
  assert.equal(readResearchHistory(fixture.dashboard).source, 'unavailable')
})

test('a source replaced with a symlink between validation and open is rejected before reading', (t) => {
  const fixture = savedResearch(t)
  const target = path.join(fixture.records, 'STATUS_CHECKPOINT.json')
  const outside = path.join(fixture.root, 'outside.json')
  fs.writeFileSync(outside, JSON.stringify({ updated_utc: '2026-10-01T12:00:00Z', worker_count: 9876 }))
  const originalOpen = fs.openSync
  let swapped = false
  fs.openSync = function (file, ...args) {
    if (file === target && !swapped) {
      swapped = true
      fs.renameSync(target, `${target}.saved`)
      fs.symlinkSync(outside, target)
    }
    return originalOpen.call(this, file, ...args)
  }
  try {
    const output = readResearchStatus(fixture.dashboard, new Date('2026-10-01T12:00:30Z'))
    assert.equal(swapped, true)
    assert.equal(output.source, 'unavailable')
    assert.equal(output.data.saved_worker_count, undefined)
  } finally { fs.openSync = originalOpen }
})

test('a same-size in-place source edit with restored mtime invalidates the read', (t) => {
  const fixture = savedResearch(t)
  const target = path.join(fixture.records, 'STATUS_CHECKPOINT.json')
  const originalRead = fs.readSync
  let changed = false
  fs.readSync = function (...args) {
    const result = originalRead.apply(this, args)
    if (!changed) {
      changed = true
      fs.writeFileSync(target, fixture.files['STATUS_CHECKPOINT.json'].replace('STOPPED', 'RUNNING'))
      fs.utimesSync(target, new Date('2026-10-01T12:00:00Z'), new Date('2026-10-01T12:00:00Z'))
    }
    return result
  }
  try { assert.equal(readResearchStatus(fixture.dashboard).source, 'unavailable') }
  finally { fs.readSync = originalRead }
})

const envelope = (id, units = 1, checkedAt = '2026-10-01T12:00:00Z') => ({ schema_version: 'aios.dashboard.v1', source: 'runtime', mode: 'LIVE_BLOCKED', data: { read_only: true, evidence_snapshot_id: id, accepted_market_units: units, checked_at: checkedAt } })

test('view refuses demonstration, trading-mode and unavailable envelopes', () => {
  const saved = envelope('test')
  assert.equal(researchData(saved), saved.data)
  for (const invalid of [null, { ...saved, source: 'demonstration' }, { ...saved, source: 'unavailable' }, { ...saved, mode: 'PAPER' }, { ...saved, data: { read_only: false } }]) assert.equal(researchData(invalid), null)
  assert.match(researchChange(saved, null), /Baseline unavailable/)
  assert.match(researchChange(envelope('b', 3), envelope('a', 1)), /2 additional/)
  assert.match(researchChange(envelope('b', 0), envelope('a', 1)), /decreased/)
  assert.match(researchChange(envelope('b', null), envelope('a', 1)), /unavailable/)
})

test('refreshing the same evidence never replaces the previous change baseline', () => {
  let state = dashboardReducer(initialDashboardState, { type: 'RESEARCH_STATUS', payload: envelope('a', 1) })
  state = dashboardReducer(state, { type: 'RESEARCH_STATUS', payload: envelope('b', 2, '2026-10-01T12:00:01Z') })
  state = dashboardReducer(state, { type: 'RESEARCH_STATUS', payload: envelope('b', 2, '2026-10-01T12:00:02Z') })
  assert.equal(state.previousResearchStatus.data.evidence_snapshot_id, 'a')
  state = dashboardReducer(state, { type: 'SUPPORTING_SNAPSHOT', payload: { researchStatus: null }, errors: { researchStatus: 'ACCESS_CLOSED' } })
  assert.equal(state.previousResearchStatus, null)
  assert.equal(state.researchStatus, null)
})

test('polling and stream responses cannot roll evidence backward or replace a tied observation', () => {
  const older = envelope('a', 1, '2026-10-01T12:00:00Z')
  const newer = envelope('b', 2, '2026-10-01T12:00:01Z')
  for (const type of ['RESEARCH_STATUS', 'SUPPORTING_SNAPSHOT']) {
    const action = (value) => ({ type, payload: type === 'SUPPORTING_SNAPSHOT' ? { researchStatus: value } : value })
    let state = dashboardReducer(initialDashboardState, action(newer))
    state = dashboardReducer(state, action(older))
    assert.equal(state.researchStatus, newer)
    assert.equal(state.previousResearchStatus, null)
    state = dashboardReducer(state, action(envelope('c', 99, newer.data.checked_at)))
    assert.equal(state.researchStatus, newer)
    state = dashboardReducer(state, action(envelope('b', 2, '2026-10-01T12:00:02Z')))
    assert.match(researchChange(state.researchStatus, state.previousResearchStatus), /Baseline unavailable/)
    state = dashboardReducer(state, action({ ...newer, data: { ...newer.data, checked_at: 'invalid' } }))
    assert.equal(state.researchStatus, null)
  }
})

test('candidate filters combine locally and do not mutate records', () => {
  const rows = [{ receipt_id: 'r1', candidate_id: 'carry-test', fingerprint: 'abcd', family: 'CARRY', route: 'COLD' }, { receipt_id: 'r2', candidate_id: 'trend-test', family: 'TREND', route: 'HOT' }]
  assert.deepEqual(filterResearchRows(rows, { search: ' ABcD ', family: 'CARRY', route: 'COLD' }), [rows[0]])
  assert.equal(filterResearchRows(rows, { family: 'TREND', route: 'COLD' }).length, 0)
  assert.equal(rows.length, 2)
})
