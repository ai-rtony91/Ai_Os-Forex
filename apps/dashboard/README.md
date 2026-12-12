# AIOS Dashboard

## Obsidian Liquid Terminal

The React application is the local integrated AIOS web experience. Run `npm run build` and then `npm start` for the loopback integrated preview. During Vite development, run `npm run start:api` in one terminal and `npm run dev` in another. It provides a visual identity gate, eight History API routes, deterministic demonstration data, versioned sanitized read models, Server-Sent Events, read-only broker status, local-only private gallery mapping, and draft-only strategy validation.

Demonstration values are always labeled `DEMONSTRATION DATA — NOT BROKER DATA`. Authentication providers, Cloudflare, deployment, broker connectivity, credentials, trade execution, and shell execution are not configured or authorized.

## Legacy Canonical Forex Dashboard

The preserved focused Forex campaign dashboard is:

`apps/dashboard/aios-forex-dashboard.html`

It is a focused, low-clutter operator surface for the 30-trade forward paper campaign and the evidence needed to judge Forex readiness.

## Legacy Surface Status

The page is a static, read-only UI. Its data contract is not connected, so unavailable evidence is labeled `PENDING` or `NOT CONNECTED`. It separates:

- forward paper evidence from genuine pretend-money trades;
- historical and research evidence from development replay and statistical analysis;
- readiness and safety evidence from governed gates and controls.

Historical results must never be presented as forward PAPER30 progress.

## Safety Boundary

This dashboard has no broker execution, credentials, account identifiers, live-order control, backend activation, network submission, persistence, or hidden automation. `LIVE DISABLED` is a safety status, not a control.

## Legacy Dashboard

`apps/dashboard/AIOS_STATIC_PREVIEW.html` is the noncanonical legacy planetary dashboard. It remains in the repository only while existing build, manifest, companion UI, and validator dependencies still reference it. New Forex dashboard work must target the canonical page above.

## Validation

Run `npm run lint`, `npm run test`, and `npm run build`. No deployment follows automatically.

## Saved Forex research progress

The existing System Status page now includes a read-only research panel from
`GET /api/v1/research/status`. It reads only the fixed S6 checkpoint and receipt
ledger. Reads are bounded, handles are promptly closed, and paths/commands/raw
checkpoint data are not sent to the browser. The view separates accepted market
jobs, recorded configuration exposures, cost checks, and campaign budget bounds.

The existing S6 launcher now publishes a narrow market-owner observation under
its next matching source-pinned grant. The endpoint checks four fixed code pins,
separates heartbeat, useful progress, accepted-result and metadata clocks, and
labels fresh activity `ACTIVE_OWNER_REPORTED`. It does not probe processes.
Absent observations, stale progress and changed code never imply running work.
Goal and builder observations remain UNKNOWN until their existing owners connect.
Saved states are labelled as saved states; fetching an old record does not make it fresh.
Missing counts are UNKNOWN, not zero. A finished batch or HOT label cannot mark
a verified edge. Receipt structure/deduplication checks are not independent
revalidation of the scientific outputs. This change cannot launch, sign, trade,
restart a worker, access market-price files, or publish a deployment.

`GET /api/v1/research/history` joins the existing acceptance, post-mortem and
Hot/Cold records with bounded reads. Optional `fingerprint` (64 lowercase hex)
and `family` (safe identity) filters cannot choose files. The Post-Mortem page
reuses these links. Research SSE events refresh this view; UI stream heartbeats
are never research progress. The existing authentication and routes remain.
There is no research MCP server or market queue action in this build. Monthly
admission, real scout counts and independent proof remain blocked/unconnected.

## Evidence-only research view

Reports opens the research evidence view using the existing status and history
feeds. It includes local candidate/family/route filters, receipt details, failed
gates, bounded source fingerprints, and changes between saved snapshots observed
in the current session. Other report placeholders remain under Other reports.
The Assistant drawer links to Reports; it performs no model inference.

Every API/evidence request passes the existing server-owned authentication check
before data is read, including the event stream and supporting projection routes.
Missing configuration, rejected Access assertions, and missing, expired or forged
session cookies close access. Streams close at session expiry. Browser role
headers and query strings do not grant access. This change adds no role grants,
execution permissions, signing, broker connections, model calls, or persisted
research state.

Cookie signatures are bound to their state, pending-identity or session purpose;
renaming a pending cookie cannot complete sign-in. Cookies created before this
format change require sign-in again. Research readers reject symlinks, opened-file
identity changes and in-place writes, including writes with restored file times.
Polling and stream updates use the server's observation time; older responses and
timestamp ties cannot roll the displayed evidence backward.

The owner identifies Agentic Supervisor 1 as the current name for CREW SUP.
That is an orchestration identity, not a new web access role and not an alias for
MAIN. Existing BOSS and supervisor authority remains outside this display layer.
No private runtime assignment was available in this checkout; this view neither
creates one nor claims to verify an active supervisor process.

Source hashes identify the exact bounded files read, not independent scientific
verification. File times, checkpoint times, and request times remain distinct.
The source returns at most 200 history rows; local filtering applies to that
loaded set. Missing data and demonstration envelopes never become research proof.

The browser check is `tests/research-evidence.browser.mjs`. Run it against a
built local dashboard with `AIOS_PLAYWRIGHT_MODULE` pointing to Playwright and
`AIOS_AXE_SCRIPT` pointing to the installed axe-core script. It defaults to
`http://127.0.0.1:3000`; `AIOS_DASHBOARD_TEST_URL` can select another local server.
It uses synthetic session/data responses inside the test browser only, checks
desktop and phone widths, and saves screenshots plus full and scoped axe results
under `AIOS_UI_EVIDENCE_DIR` (default `/tmp/aios-research-evidence`). These checks
do not prove deployed authentication, live source availability, or physical-phone
operation. Incomplete accessibility findings still require review.
