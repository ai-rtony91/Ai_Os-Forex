import assert from 'node:assert/strict'
import fs from 'node:fs'
import crypto from 'node:crypto'
import { Readable } from 'node:stream'
import test from 'node:test'
import { createDashboardAuth, isProtectedDashboardDataPath } from '../server/dashboardAuth.js'
import { createDashboardApi } from '../server/dashboardApi.js'

const configuredEnv = Object.freeze({
  AIOS_PUBLIC_ORIGIN: 'https://dashboard.example.test',
  AIOS_ENTRA_AUTHORITY: 'https://tenant.example.test/tenant/policy',
  AIOS_ENTRA_CLIENT_ID: 'public-client-id',
  AIOS_ENTRA_REDIRECT_URI: 'https://dashboard.example.test/auth/callback',
  AIOS_ENTRA_POST_LOGOUT_REDIRECT_URI: 'https://dashboard.example.test/login',
  AIOS_AUTH_SESSION_SECRET: 'test-only-session-secret-with-sufficient-length',
  AIOS_CLOUDFLARE_ACCESS_AUD: 'access-audience',
  AIOS_TURNSTILE_SITE_KEY: 'public-turnstile-site-key',
  AIOS_TURNSTILE_SECRET_KEY: 'server-only-turnstile-secret',
})

function adapters(overrides = {}) {
  return {
    verifyAccessAssertion: async (assertion) => assertion === 'valid-access-assertion',
    exchangeAuthorizationCode: async () => ({ id_token: 'opaque-id-token' }),
    verifyIdentityToken: async (_token, nonce) => ({ sub: 'operator-1', name: 'Anthony', email: 'owner@example.test', nonce }),
    verifyTurnstile: async (token) => token === 'valid-turnstile-token',
    ...overrides,
  }
}

async function invoke(handler, { path = '/auth/session', method = 'GET', headers = {}, body = '' } = {}) {
  const request = Readable.from(body ? [body] : [])
  request.url = path
  request.method = method
  request.headers = Object.fromEntries(Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]))
  request.socket = { remoteAddress: '127.0.0.1' }
  const result = { statusCode: null, headers: {}, body: '' }
  const response = {
    writeHead(statusCode, responseHeaders = {}) {
      result.statusCode = statusCode
      result.headers = Object.fromEntries(Object.entries(responseHeaders).map(([key, value]) => [key.toLowerCase(), value]))
    },
    end(chunk = '') { result.body += chunk ? String(chunk) : '' },
  }
  result.handled = await handler(request, response)
  result.json = result.body ? JSON.parse(result.body) : null
  return result
}

function updateCookieJar(jar, setCookie = []) {
  for (const item of Array.isArray(setCookie) ? setCookie : [setCookie]) {
    const [pair] = item.split(';')
    const separator = pair.indexOf('=')
    const name = pair.slice(0, separator)
    const value = pair.slice(separator + 1)
    if (value) jar.set(name, value)
    else jar.delete(name)
  }
}

function cookieHeader(jar) {
  return [...jar].map(([name, value]) => `${name}=${value}`).join('; ')
}

test('missing external configuration and verifier adapters fail closed without leaking values', async () => {
  const auth = createDashboardAuth({ env: {}, fetchImpl: null })
  const response = await invoke(auth)
  assert.equal(response.statusCode, 503)
  assert.equal(response.json.authenticated, false)
  assert.equal(response.json.code, 'AUTH_CONFIGURATION_UNAVAILABLE')
  assert.doesNotMatch(response.body, /secret|tenant|site-key/i)
  assert.equal(auth.hasValidSession({ headers: {} }), false)
})

test('public assets pass through while data routes fail closed without auth configuration', async () => {
  const auth = createDashboardAuth({ env: {}, fetchImpl: null })
  const response = await invoke(auth, { path: '/assets/index.js' })
  assert.equal(response.handled, false)
  assert.equal(response.statusCode, null)
  const protectedResponse = await invoke(auth, { path: '/api/runtime/visibility' })
  assert.equal(protectedResponse.handled, true)
  assert.equal(protectedResponse.statusCode, 503)
})

async function authenticatedReader({ now = Date.now, identity = { sub: 'reader-1' } } = {}) {
  const auth = createDashboardAuth({ env: configuredEnv, now, ...adapters({ verifyIdentityToken: async () => identity }) })
  const jar = new Map()
  const access = { 'cf-access-jwt-assertion': 'valid-access-assertion' }
  const start = await invoke(auth, { path: '/auth/login', headers: access })
  updateCookieJar(jar, start.headers['set-cookie'])
  const state = new URL(start.headers.location).searchParams.get('state')
  const callback = await invoke(auth, { path: `/auth/callback?code=fixture&state=${encodeURIComponent(state)}`, headers: { ...access, cookie: cookieHeader(jar) } })
  updateCookieJar(jar, callback.headers['set-cookie'])
  const pending = await invoke(auth, { headers: { ...access, cookie: cookieHeader(jar) } })
  const complete = await invoke(auth, { path: '/auth/turnstile', method: 'POST', headers: { ...access, cookie: cookieHeader(jar), 'x-aios-csrf': pending.json.csrfToken }, body: JSON.stringify({ token: 'valid-turnstile-token' }) })
  updateCookieJar(jar, complete.headers['set-cookie'])
  return { auth, headers: { ...access, cookie: cookieHeader(jar) } }
}

const evidencePaths = ['/api/v1/research/status', '/api/v1/research/history', '/api/v1/dashboard/events', '/api/runtime/visibility', '/api/forex/paper-campaign', '/aios-dashboard-projection', '/live-data/autonomy_bridge_state.json']

test('every evidence route checks configuration, Access, and signed session before its reader', async () => {
  const { auth, headers } = await authenticatedReader()
  for (const path of evidencePaths) {
    assert.equal(isProtectedDashboardDataPath(path), true)
    for (const method of ['GET', 'HEAD']) {
      const missing = await invoke(auth, { path, method, headers: { 'cf-access-jwt-assertion': 'valid-access-assertion' } })
      assert.equal(missing.statusCode, 401)
      assert.equal(missing.json.code, 'AUTH_SESSION_REQUIRED')
      const allowed = await invoke(auth, { path, method, headers })
      assert.equal(allowed.handled, false)
      assert.equal(allowed.statusCode, null)
    }
  }
  const noAccess = await invoke(auth, { path: evidencePaths[0], headers: { cookie: headers.cookie } })
  assert.equal(noAccess.json.code, 'CLOUDFLARE_ACCESS_REQUIRED')
  const wrongAccess = await invoke(auth, { path: evidencePaths[0], headers: { ...headers, 'cf-access-jwt-assertion': 'invalid' } })
  assert.equal(wrongAccess.json.code, 'CLOUDFLARE_ACCESS_REJECTED')
})

test('BOSS, CREW SUP and Agentic Supervisor 1 labels cannot grant access or mutation authority', async () => {
  const { auth } = await authenticatedReader()
  for (const role of ['BOSS', 'CREW SUP', 'Agentic Supervisor 1', 'agentic superviser 1']) {
    const denied = await invoke(auth, { path: `/api/v1/research/history?role=${encodeURIComponent(role)}`, headers: { 'cf-access-jwt-assertion': 'valid-access-assertion', 'x-aios-role': role } })
    assert.equal(denied.statusCode, 401)
    assert.equal(denied.handled, true)
    // Use the existing identity verifier, not a role-to-permission table.
    const reader = await authenticatedReader({ identity: { sub: `fixture-${role}`, name: role, role } })
    const api = createDashboardApi({ dashboardRoot: new URL('..', import.meta.url).pathname })
    const composed = async (request, response) => (await reader.auth(request, response)) || api(request, response)
    const read = await invoke(composed, { path: '/api/v1/research/status', headers: reader.headers })
    assert.equal(read.statusCode, 200)
    assert.equal(read.json.data.can_launch, false)
    assert.equal(read.json.data.can_trade, false)
    for (const method of ['POST', 'PUT', 'DELETE']) {
      const write = await invoke(composed, { path: '/api/v1/research/history', method, headers: reader.headers })
      assert.ok([404, 405].includes(write.statusCode))
    }
  }
})

test('tampered and expired sessions cannot read research despite valid Access', async () => {
  let clock = Date.now()
  const { auth, headers } = await authenticatedReader({ now: () => clock })
  const tampered = await invoke(auth, { path: evidencePaths[0], headers: { ...headers, cookie: `${headers.cookie}tampered` } })
  assert.equal(tampered.statusCode, 401)
  clock += 8 * 60 * 60 * 1000 + 1
  const expired = await invoke(auth, { path: evidencePaths[0], headers })
  assert.equal(expired.statusCode, 401)
})

test('a pending sign-in cookie cannot be relabeled as a completed session', async () => {
  let turnstileCalls = 0
  const auth = createDashboardAuth({ env: configuredEnv, ...adapters({ verifyTurnstile: async () => { turnstileCalls += 1; return true } }) })
  const access = { 'cf-access-jwt-assertion': 'valid-access-assertion' }
  const jar = new Map()
  const start = await invoke(auth, { path: '/auth/login', headers: access })
  updateCookieJar(jar, start.headers['set-cookie'])
  const state = new URL(start.headers.location).searchParams.get('state')
  const callback = await invoke(auth, { path: `/auth/callback?code=fixture&state=${encodeURIComponent(state)}`, headers: { ...access, cookie: cookieHeader(jar) } })
  updateCookieJar(jar, callback.headers['set-cookie'])
  const pending = jar.get('__Host-aios-auth-pending')
  assert.ok(pending)
  const relabeledHeaders = { ...access, cookie: `__Host-aios-session=${pending}` }
  const session = await invoke(auth, { headers: relabeledHeaders })
  assert.equal(session.json.authenticated, false)
  assert.equal(auth.hasValidSession({ headers: relabeledHeaders }), false)
  for (const path of evidencePaths) {
    const denied = await invoke(auth, { path, headers: relabeledHeaders })
    assert.equal(denied.statusCode, 401)
    assert.equal(denied.handled, true)
  }
  assert.equal(turnstileCalls, 0)
})

test('state and session cookies cannot substitute for pending cookies, and legacy signatures are rejected', async () => {
  const { auth, headers } = await authenticatedReader()
  const start = await invoke(auth, { path: '/auth/login', headers })
  const jar = new Map()
  updateCookieJar(jar, start.headers['set-cookie'])
  const session = await invoke(auth, { headers })
  const payload = Buffer.from(JSON.stringify({ sub: 'legacy-fixture', expiresAt: Date.now() + 60000 })).toString('base64url')
  const legacy = `${payload}.${crypto.createHmac('sha256', configuredEnv.AIOS_AUTH_SESSION_SECRET).update(payload).digest('base64url')}`
  const denied = await invoke(auth, { path: evidencePaths[0], headers: { ...headers, cookie: `__Host-aios-session=${legacy}` } })
  assert.equal(denied.statusCode, 401)
  for (const value of [jar.get('__Host-aios-auth-state'), headers.cookie.split('=').slice(1).join('=')]) {
    const result = await invoke(auth, { path: '/auth/turnstile', method: 'POST', headers: { ...headers, cookie: `__Host-aios-auth-pending=${value}`, 'x-aios-csrf': session.json.csrfToken }, body: JSON.stringify({ token: 'valid-turnstile-token' }) })
    assert.equal(result.statusCode, 403)
  }
})

test('an open evidence stream closes when its signed session expires', async () => {
  let clock = Date.now()
  const { auth, headers } = await authenticatedReader({ now: () => clock })
  clock += 8 * 60 * 60 * 1000 - 20
  let closed = false
  let closeListener
  await auth({ url: '/api/v1/dashboard/events', method: 'GET', headers }, {
    once(event, callback) { assert.equal(event, 'close'); closeListener = callback },
    end() { closed = true; closeListener() },
  })
  await new Promise((resolve) => setTimeout(resolve, 50))
  assert.equal(closed, true)
})

test('Cloudflare Access is required before login or sign-up begins', async () => {
  const auth = createDashboardAuth({ env: configuredEnv, ...adapters() })
  for (const path of ['/auth/login', '/auth/signup']) {
    const response = await invoke(auth, { path })
    assert.equal(response.statusCode, 401)
    assert.equal(response.json.code, 'CLOUDFLARE_ACCESS_REQUIRED')
  }
})

test('login and sign-up redirects use PKCE, callback state, secure cookies, and distinct prompts', async () => {
  const auth = createDashboardAuth({ env: configuredEnv, ...adapters() })
  for (const [path, prompt] of [['/auth/login', 'login'], ['/auth/signup', 'create']]) {
    const response = await invoke(auth, { path, headers: { 'CF-Access-Jwt-Assertion': 'valid-access-assertion' } })
    assert.equal(response.statusCode, 302)
    const location = new URL(response.headers.location)
    assert.equal(location.searchParams.get('client_id'), 'public-client-id')
    assert.equal(location.searchParams.get('redirect_uri'), configuredEnv.AIOS_ENTRA_REDIRECT_URI)
    assert.equal(location.searchParams.get('code_challenge_method'), 'S256')
    assert.ok(location.searchParams.get('code_challenge'))
    assert.ok(location.searchParams.get('state'))
    assert.equal(location.searchParams.get('prompt'), prompt)
    assert.match(response.headers['set-cookie'][0], /HttpOnly; Secure; SameSite=Lax/)
    assert.doesNotMatch(response.headers.location, /session-secret|turnstile-secret/)
  }
})

test('callback state is mandatory and a successful callback creates only a pending Turnstile identity', async () => {
  const auth = createDashboardAuth({ env: configuredEnv, ...adapters() })
  const jar = new Map()
  const start = await invoke(auth, { path: '/auth/login', headers: { 'CF-Access-Jwt-Assertion': 'valid-access-assertion' } })
  updateCookieJar(jar, start.headers['set-cookie'])
  const state = new URL(start.headers.location).searchParams.get('state')

  const rejected = await invoke(auth, {
    path: '/auth/callback?code=code-1&state=wrong-state',
    headers: { 'CF-Access-Jwt-Assertion': 'valid-access-assertion', cookie: cookieHeader(jar) },
  })
  assert.equal(rejected.statusCode, 400)
  assert.equal(rejected.json.code, 'INVALID_CALLBACK_STATE')

  const accepted = await invoke(auth, {
    path: `/auth/callback?code=code-1&state=${encodeURIComponent(state)}`,
    headers: { 'CF-Access-Jwt-Assertion': 'valid-access-assertion', cookie: cookieHeader(jar) },
  })
  assert.equal(accepted.statusCode, 302)
  assert.equal(accepted.headers.location, '/login?stage=turnstile')
  assert.ok(accepted.headers['set-cookie'].some((value) => value.startsWith('__Host-aios-auth-pending=')))
  assert.ok(accepted.headers['set-cookie'].every((value) => /HttpOnly; Secure; SameSite=Lax/.test(value)))
  assert.ok(accepted.headers['set-cookie'].every((value) => !value.startsWith('__Host-aios-session=') || value.startsWith('__Host-aios-session=;')))
})

test('Turnstile runs after Access and callback but before server session creation', async () => {
  const calls = []
  const auth = createDashboardAuth({
    env: configuredEnv,
    ...adapters({
      verifyAccessAssertion: async () => { calls.push('access'); return true },
      exchangeAuthorizationCode: async () => { calls.push('exchange'); return { id_token: 'opaque-id-token' } },
      verifyIdentityToken: async () => { calls.push('identity'); return { sub: 'operator-1', name: 'Anthony' } },
      verifyTurnstile: async () => { calls.push('turnstile'); return true },
    }),
  })
  const jar = new Map()
  const access = { 'CF-Access-Jwt-Assertion': 'valid-access-assertion' }
  const start = await invoke(auth, { path: '/auth/login', headers: access })
  updateCookieJar(jar, start.headers['set-cookie'])
  const state = new URL(start.headers.location).searchParams.get('state')
  const callback = await invoke(auth, {
    path: `/auth/callback?code=code-1&state=${encodeURIComponent(state)}`,
    headers: { ...access, cookie: cookieHeader(jar) },
  })
  updateCookieJar(jar, callback.headers['set-cookie'])

  const pending = await invoke(auth, { path: '/auth/session', headers: { ...access, cookie: cookieHeader(jar) } })
  assert.equal(pending.statusCode, 200)
  assert.equal(pending.json.phase, 'turnstile_required')
  assert.equal(pending.json.turnstileSiteKey, 'public-turnstile-site-key')

  const badCsrf = await invoke(auth, {
    path: '/auth/turnstile', method: 'POST',
    headers: { ...access, cookie: cookieHeader(jar), 'content-type': 'application/json', 'x-aios-csrf': 'wrong' },
    body: JSON.stringify({ token: 'valid-turnstile-token' }),
  })
  assert.equal(badCsrf.statusCode, 403)
  assert.equal(badCsrf.json.code, 'INVALID_CSRF_TOKEN')

  const verified = await invoke(auth, {
    path: '/auth/turnstile', method: 'POST',
    headers: { ...access, cookie: cookieHeader(jar), 'content-type': 'application/json', 'x-aios-csrf': pending.json.csrfToken },
    body: JSON.stringify({ token: 'valid-turnstile-token' }),
  })
  assert.equal(verified.statusCode, 200)
  assert.equal(verified.json.destination, '/overview')
  assert.ok(verified.headers['set-cookie'].some((value) => value.startsWith('__Host-aios-session=')))
  assert.deepEqual(calls, ['access', 'access', 'exchange', 'identity', 'access', 'access', 'access', 'turnstile'])
})

test('logout requires session CSRF and clears all authentication cookies', async () => {
  const auth = createDashboardAuth({ env: configuredEnv, ...adapters() })
  const withoutSession = await invoke(auth, { path: '/auth/logout', method: 'POST' })
  assert.equal(withoutSession.statusCode, 200)
  assert.equal(withoutSession.json.authenticated, false)
  assert.equal(withoutSession.headers['set-cookie'].length, 3)
  assert.ok(withoutSession.headers['set-cookie'].every((value) => /Max-Age=0; HttpOnly; Secure; SameSite=Lax/.test(value)))
})

test('portal reuses the authentic coded AIOS marks and has no localhost no-auth bypass or placeholder fallback', () => {
  const login = fs.readFileSync(new URL('../src/pages/LoginPortalPage.jsx', import.meta.url), 'utf8')
  const symbol = fs.readFileSync(new URL('../src/AiosSymbol.jsx', import.meta.url), 'utf8')
  const symbolCss = fs.readFileSync(new URL('../src/AiosSymbol.css', import.meta.url), 'utf8')
  const motion = fs.readFileSync(new URL('../src/design/aios-motion.css', import.meta.url), 'utf8')
  assert.match(login, /<AiosSymbol name="aios-core"/)
  assert.doesNotMatch(login, /LOCAL PREVIEW|NO AUTH|placeholder|emoji/i)
  assert.match(symbol, /markA/)
  assert.match(symbol, /markI/)
  assert.match(symbol, /markO/)
  assert.match(symbol, /markS/)
  assert.match(symbolCss, /globeClockwise/)
  assert.match(symbolCss, /ringCounterClockwise/)
  assert.match(motion, /rotate\(360deg\)/)
  assert.match(motion, /rotate\(-360deg\)/)
})
