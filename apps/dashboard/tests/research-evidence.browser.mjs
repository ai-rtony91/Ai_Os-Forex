// Run after npm run build with the dashboard server on AIOS_DASHBOARD_TEST_URL.
// Only this browser context uses synthetic API/session fixtures; production auth is unchanged.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import process from 'node:process'

const { chromium } = await import(process.env.AIOS_PLAYWRIGHT_MODULE || 'playwright')
const base = process.env.AIOS_DASHBOARD_TEST_URL || 'http://127.0.0.1:3000'
const out = process.env.AIOS_UI_EVIDENCE_DIR || '/tmp/aios-research-evidence'
const axePath = process.env.AIOS_AXE_SCRIPT
assert.ok(axePath, 'Set AIOS_AXE_SCRIPT to the installed pinned axe-core script')
await fs.mkdir(out, { recursive: true })
const html = await fs.readFile(new URL('../dist/index.html', import.meta.url), 'utf8')
const fixture = (data, source = 'runtime') => ({ schema_version: 'aios.dashboard.v1', source, mode: 'LIVE_BLOCKED', freshness: 'STALE', as_of: '2026-10-01T12:00:00Z', data })
const records = [{ record_id: 'RESULT_RECEIPTS.jsonl', sha256: 'f'.repeat(64), saved_at: '2026-10-01T12:00:00Z' }]
const status = fixture({ read_only: true, evidence_snapshot_id: 'a'.repeat(64), checked_at: '2026-10-01T12:00:30Z', accepted_market_units: 2, hot_recorded_results: 1, cold_exact_results: 1, last_saved_at: '2026-10-01T12:00:00Z', saved_stop_class: 'OWNER_ACTION_REQUIRED', live_worker_state: 'NOT_CONNECTED', source_records: records })
const rows = ['carry', 'trend'].map((name, index) => ({ receipt_id: `fixture-${name}`, candidate_id: `${name}-candidate`, fingerprint: String(index + 1).repeat(64), result_hash: 'c'.repeat(64), family: name.toUpperCase(), route: index ? 'HOT' : 'COLD_EXACT_TEST', postmortem_linked: !index, failed_gates: index ? [] : ['after_cost'], proof_state: 'DEVELOPMENT_USED_NOT_INDEPENDENT_EDGE', rejection_scope: 'FROZEN_EXACT_TEST_SCOPE_UNCHANGED' }))
const history = fixture({ read_only: true, evidence_snapshot_id: 'b'.repeat(64), rows, total_matched: 2, source_records: records })
const browser = await chromium.launch({ executablePath: process.env.AIOS_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox'] })
const results = []
try {
  for (const viewport of [{ width: 1440, height: 1050 }, { width: 390, height: 844 }]) {
    const context = await browser.newContext({ viewport, reducedMotion: 'reduce' })
    const page = await context.newPage()
    const errors = []
    const writes = []
    let state = 'saved'
    page.on('pageerror', (error) => errors.push(error.message))
    await page.route('**/*', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (request.method() !== 'GET') writes.push(`${request.method()} ${url.pathname}`)
      if (url.origin !== new URL(base).origin) throw new Error(`Unexpected external request: ${url.origin}`)
      if (request.isNavigationRequest() && ['/reports', '/overview'].includes(url.pathname)) return route.fulfill({ contentType: 'text/html', body: html })
      if (url.pathname === '/auth/session') return route.fulfill({ json: { authenticated: true, phase: 'authenticated', identity: { name: 'Synthetic browser test' } } })
      if (url.pathname === '/api/v1/dashboard/events') return route.fulfill({ contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {"source":"test"}\n\n' })
      if (url.pathname.startsWith('/api/') || url.pathname === '/aios-dashboard-projection') {
        if (url.pathname.startsWith('/api/v1/research/')) {
          if (state === 'unavailable') return route.fulfill({ status: 401, json: { code: 'AUTH_SESSION_REQUIRED' } })
          const payload = structuredClone(url.pathname.endsWith('/status') ? status : history)
          if (state === 'demonstration') payload.source = 'demonstration'
          if (state === 'empty' && payload.data.rows) { payload.data.rows = []; payload.data.total_matched = 0 }
          return route.fulfill({ json: payload })
        }
        return route.fulfill({ json: fixture({}, 'unavailable') })
      }
      return route.continue()
    })
    await page.goto(`${base}/reports`)
    const panel = page.locator('.researchEvidence')
    await page.getByRole('button', { name: /carry-candidate/ }).waitFor()
    await page.getByRole('button', { name: /carry-candidate/ }).click()
    assert.match(await panel.innerText(), /after_cost/)
    assert.match(await panel.innerText(), /STALE/)
    const search = page.getByRole('searchbox', { name: /Search candidate/ })
    await search.fill('not-present')
    assert.match(await panel.innerText(), /No records match/)
    await search.fill('')
    await page.getByLabel('Mechanism family').selectOption('TREND')
    assert.equal(await page.getByRole('button', { name: /carry-candidate/ }).count(), 0)
    await page.getByLabel('Mechanism family').selectOption('')
    await page.getByLabel('Recorded route').selectOption('COLD_EXACT_TEST')
    assert.equal(await page.getByRole('button', { name: /trend-candidate/ }).count(), 0)
    await page.getByLabel('Recorded route').selectOption('')
    await search.focus()
    await page.keyboard.press('Tab')
    assert.equal(await page.getByLabel('Mechanism family').evaluate((node) => node === document.activeElement), true)
    const summary = page.getByText('Status source records (1)', { exact: true })
    await summary.focus()
    await page.keyboard.press('Enter')
    assert.equal(await page.locator('.researchSources').first().getAttribute('open'), '')
    await page.getByRole('button', { name: /carry-candidate/ }).click()
    await page.addScriptTag({ path: axePath })
    const fullScan = await page.evaluate(async () => window.axe.run(document))
    const scopedScan = await page.evaluate(async () => window.axe.run(document.querySelector('.researchEvidence')))
    await fs.writeFile(path.join(out, `axe-${viewport.width}.json`), JSON.stringify({ full: fullScan, research: scopedScan }, null, 2))
    assert.deepEqual(scopedScan.violations.map((item) => ({ id: item.id, nodes: item.nodes.map((node) => node.target) })), [])
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, 'Unexpected horizontal page overflow')
    await page.screenshot({ path: path.join(out, `research-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: 'Other reports', exact: true }).click()
    await page.getByText('READ-ONLY REPORT PREVIEW', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Research evidence', exact: true }).click()
    if (viewport.width > 760) {
      await page.getByRole('button', { name: 'AIOS Assistant', exact: true }).click()
      await page.getByRole('button', { name: 'Open research evidence', exact: true }).click()
    } else {
      // The existing mobile shell hides all toolbar utilities. Exercise its
      // supported Reports navigation, not a nonexistent mobile Assistant entry.
      assert.equal(await page.getByRole('button', { name: 'AIOS Assistant', exact: true }).isVisible(), false)
      await page.locator('.navigationRail').getByRole('button', { name: 'Overview' }).click()
      await page.locator('.navigationRail').getByRole('button', { name: 'Reports' }).click()
    }
    assert.equal(new URL(page.url()).pathname, '/reports')
    for (const scenario of ['unavailable', 'demonstration', 'empty']) {
      state = scenario
      await page.reload()
      await panel.waitFor()
      await page.getByText(scenario === 'empty' ? 'No research receipts recorded.' : 'Research status unavailable.', { exact: false }).waitFor()
      assert.equal(await page.getByRole('button', { name: /carry-candidate/ }).count(), 0)
      if (scenario === 'unavailable') await page.screenshot({ path: path.join(out, `unavailable-${viewport.width}.png`), fullPage: true })
    }
    assert.deepEqual(errors, [])
    assert.deepEqual(writes, [])
    results.push({ viewport, interactions: 'PASS', entry: viewport.width > 760 ? 'Assistant and Reports' : 'Reports; existing mobile Assistant toolbar is hidden', horizontalOverflow: false, researchAxeViolations: scopedScan.violations.length, researchAxeIncomplete: scopedScan.incomplete.map((item) => item.id), fullPageAxeViolations: fullScan.violations.map((item) => item.id), fullPageAxeIncomplete: fullScan.incomplete.map((item) => item.id), errors, writes })
    await context.close()
  }
} finally { await browser.close() }
await fs.writeFile(path.join(out, 'browser-results.json'), JSON.stringify({ synthetic: true, playwright: 'see installed package version', results }, null, 2))
console.log(JSON.stringify(results, null, 2))
