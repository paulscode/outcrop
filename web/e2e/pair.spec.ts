import { test } from '@playwright/test'
import { chat, consoleApi, expect, GATEWAY } from './helpers'

// Pairing end to end: the window opened on the Connect page, a computer asking the gateway (as fieldbook setup does),
// the request appearing live, approval by the last four characters of its code, and the token collected and working.

test.afterEach(async ({ request }) => {
  await consoleApi(request, 'POST', '/api/pairing/close', {})
})

test('a computer pairs: approved in the console, its token collected and used', async ({ page, request }) => {
  await page.goto('/connect')
  const panel = page.getByTestId('pair-panel')
  await expect(panel).toBeVisible()
  await panel.getByTestId('pair-open').click()
  await expect(panel.getByTestId('pair-left')).toHaveText(/^(10:00|9:\d\d)$/)
  expect((await (await request.get(`${GATEWAY}/health`)).json()).pairing).toBe('open')

  // the computer asks (no Origin, no Sec-Fetch-Site: a program, not a web page)
  const name = `e2e-laptop-${Date.now() % 100000}`
  const ask = await request.post(`${GATEWAY}/v1/outcrop/pair`, {
    data: { name, wants: ['inference'] },
    headers: { 'User-Agent': 'fieldbook/0.1.0', 'X-Outcrop-App': 'fieldbook/0.1.0' },
  })
  expect(ask.status()).toBe(201)
  const d = await ask.json()
  const [first, last] = d.code.split('-')

  // it shows up at once, with half its code
  const row = panel.getByTestId('pair-request').filter({ hasText: name })
  await expect(row).toContainText(`${first}-····`)
  await expect(row).not.toContainText(last)
  const waiting = await request.post(`${GATEWAY}/v1/outcrop/pair/collect`, { data: { id: d.id, secret: d.secret } })
  expect(waiting.status()).toBe(202)

  // approve: the wrong four characters first, then the right ones
  await row.getByTestId('pair-approve-open').click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText(`Approve ${name}`)
  const wrong = last === '2222' ? '3333' : '2222'
  await dialog.getByTestId('pair-code').fill(wrong)
  await dialog.getByTestId('pair-approve').click()
  await expect(dialog.getByRole('alert')).toContainText('not the last four characters')
  await dialog.getByTestId('pair-code').fill(last.toLowerCase())
  await page.screenshot({ path: 'test-results/screenshots/connect-pair-approve.png' })
  await dialog.getByTestId('pair-approve').click()
  await expect(dialog).toBeHidden()
  // one computer: the window closes once it is approved, and the row waits for the collection
  await expect(panel.getByTestId('pair-approved')).toContainText(`approved as ${name}`)
  expect((await (await request.get(`${GATEWAY}/health`)).json()).pairing).toBe('closed')

  // the computer collects its token, once
  await page.waitForTimeout(1100)
  const got = await request.post(`${GATEWAY}/v1/outcrop/pair/collect`, { data: { id: d.id, secret: d.secret } })
  expect(got.status()).toBe(200)
  const g = await got.json()
  expect(g.status).toBe('approved')
  expect(g.name).toBe(name)
  expect(g.token).toMatch(/^lls_/)
  expect(g.scopes).toEqual(['inference'])
  expect(await chat(request, g.token)).toBe(200)
  await expect(panel.getByTestId('pair-request')).toHaveCount(0)
  await page.waitForTimeout(1100)
  const again = await request.post(`${GATEWAY}/v1/outcrop/pair/collect`, { data: { id: d.id, secret: d.secret } })
  expect([403, 404]).toContain(again.status())

  // it is an ordinary token on Access now
  const tokens = await (await consoleApi(request, 'GET', '/api/tokens')).json()
  const t = tokens.find((x: { name: string; status: string }) => x.name === name && x.status === 'active')
  expect(t.kind).toBe('user')
  expect(t.listeners).toEqual(['openai'])
  await page.screenshot({ path: 'test-results/screenshots/connect-paired.png', fullPage: true })
})

test('the Fieldbook tile leads with pairing: open, a computer asks, approve, and it says Connected', async ({ page, request }) => {
  // a token with the name the computer will ask under: approving with Replace, its requests must not say Connected
  const name = `e2e-fb-${Date.now() % 100000}`
  const old = await (await consoleApi(request, 'POST', '/api/tokens', { name, scopes: ['inference'], listeners: ['openai'], expires: '30d' })).json()
  expect(old.plaintext).toMatch(/^lls_/)

  await page.goto('/connect')
  await page.getByTestId('app-fieldbook').click()
  await expect(page).toHaveURL(/app=fieldbook/)
  const first = page.getByTestId('pair-first')
  await expect(first.getByRole('heading', { name: 'Connect Fieldbook by pairing' })).toBeFocused()
  await expect(page.getByTestId('connect-create')).toHaveCount(0)
  // the steps in the order they are done: open pairing, type the name on the computer, approve
  const steps = first.locator('h3')
  await expect(steps).toHaveText([/^1\s*Open pairing here$/, /^2\s*On the computer you code on, type this server's name$/, /^3\s*Approve the computer here when it asks$/])
  const st = await (await consoleApi(request, 'GET', '/api/state')).json()
  const host = st.urls.hostname || st.urls.addresses[0]
  const server = st.urls.openai_port === 8080 ? host : `${host}:${st.urls.openai_port}`
  await expect(first.getByTestId('pair-server')).toHaveText(server)
  await expect(first.getByTestId('pair-step-type')).toContainText(`fieldbook setup --server ${server}`)
  await expect(first.getByTestId('pair-step-type')).toContainText("In VS Code's Fieldbook panel: type it and click Connect")
  await page.screenshot({ path: 'test-results/screenshots/connect-fieldbook-pair.png', fullPage: true })

  // 1: open pairing
  await first.getByTestId('pair-step-open').getByTestId('pair-open').click()
  await expect(first.getByTestId('pair-left')).toHaveText(/^(10:00|9:\d\d)$/)
  await expect(first.getByTestId('pair-step-approve')).toContainText('Waiting for a computer to ask')

  // 2: a stand-in for the computer asks, as fieldbook setup does
  const ask = await request.post(`${GATEWAY}/v1/outcrop/pair`, {
    data: { name, wants: ['inference'] },
    headers: { 'User-Agent': 'fieldbook/0.1.0', 'X-Outcrop-App': 'fieldbook/0.1.0' },
  })
  expect(ask.status()).toBe(201)
  const d = await ask.json()
  const last = d.code.split('-')[1]

  // 3: approve it, replacing the token of that name
  const row = first.getByTestId('pair-step-approve').getByTestId('pair-request').filter({ hasText: name })
  await expect(row).toContainText('· Fieldbook')
  await page.screenshot({ path: 'test-results/screenshots/connect-fieldbook-asking.png', fullPage: true })
  await row.getByTestId('pair-approve-open').click()
  const dialog = page.getByRole('dialog')
  await dialog.getByTestId('pair-code').fill(last)
  await expect(dialog.getByTestId('pair-taken')).toBeVisible()
  await dialog.getByRole('checkbox', { name: `Replace ${name}` }).click()
  await dialog.getByTestId('pair-approve').click()
  await expect(dialog).toBeHidden()
  await expect(first.getByTestId('pair-awaiting')).toContainText(`Approved as ${name}`)

  // the old token of the same name makes a request: not this computer, so not Connected
  const send = (token: string) =>
    request.post(`${GATEWAY}/v1/chat/completions`, {
      headers: { Authorization: `Bearer ${token}`, 'User-Agent': 'node', 'X-Outcrop-App': 'fieldbook/0.1.0', 'Content-Type': 'application/json' },
      data: { model: 'x', max_tokens: 16, messages: [{ role: 'user', content: 'hello' }] },
      timeout: 120_000,
    })
  expect((await send(old.plaintext)).status()).toBe(200)
  await page.waitForTimeout(2000)
  await expect(first.getByTestId('pair-connected')).toHaveCount(0)

  // it collects its token and makes its first request: Connected
  await page.waitForTimeout(1100)
  const got = await request.post(`${GATEWAY}/v1/outcrop/pair/collect`, { data: { id: d.id, secret: d.secret } })
  expect(got.status()).toBe(200)
  const g = await got.json()
  expect((await send(g.token)).status()).toBe(200)
  await expect(first.getByTestId('pair-connected')).toContainText(`Connected: Fieldbook from`, { timeout: 60_000 })
  await expect(first.getByTestId('pair-connected')).toContainText(`as ${name}`)
  await page.screenshot({ path: 'test-results/screenshots/connect-fieldbook-connected.png', fullPage: true })
})

test("the browser's Back from an app's settings lets the next app start afresh", async ({ page }) => {
  await page.goto('/connect')
  await page.getByTestId('app-claude-code').click()
  await page.getByLabel('Token name').fill(`cc-back-${Date.now() % 100000}`)
  await page.getByTestId('connect-create').click()
  await expect(page.getByTestId('connect-status')).toBeVisible()
  await page.goBack()
  await expect(page).not.toHaveURL(/app=/)
  await page.getByTestId('app-open-webui').click()
  await expect(page.getByTestId('connect-create')).toBeVisible()
})

test('the Fieldbook tile: Make a token by hand instead makes its token as before', async ({ page }) => {
  await page.goto('/connect?app=fieldbook')
  await page.getByTestId('connect-by-hand').click()
  await expect(page).toHaveURL(/how=token/)
  await expect(page.getByTestId('pair-first')).toHaveCount(0)
  const name = `fb-hand-${Date.now() % 100000}`
  await page.getByLabel('Token name').fill(name)
  await page.getByTestId('connect-create').click()
  const token = (await page.getByTestId('connect-token').first().textContent())!.trim()
  expect(token).toMatch(/^lls_/)
  await expect(page.getByText('Fieldbook settings')).toBeVisible()
  await expect(page.getByText('offers Paste a token instead: choose it, and paste this token')).toBeVisible()
  await expect(page.getByTestId('connect-status')).toContainText('Waiting for the first request from Fieldbook')
})

test('a web page cannot pair, and a rejected computer is told', async ({ page, request }) => {
  await page.goto('/connect')
  const panel = page.getByTestId('pair-panel')
  await panel.getByTestId('pair-open').click()
  await expect(panel.getByTestId('pair-left')).toBeVisible()
  // the browser itself, from the console's page: refused (it carries an Origin), and no CORS answer
  const fromPage = await page.evaluate(async (gw) => {
    try {
      const r = await fetch(`${gw}/v1/outcrop/pair`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"name":"page"}' })
      return `status ${r.status}`
    } catch {
      return 'blocked'
    }
  }, GATEWAY)
  expect(fromPage).toBe('blocked')
  const withOrigin = await request.post(`${GATEWAY}/v1/outcrop/pair`, { data: { name: 'page' }, headers: { Origin: 'http://localhost' } })
  expect(withOrigin.status()).toBe(403)
  await expect(panel.getByText('Waiting for a computer to ask')).toBeVisible()

  const d = await (await request.post(`${GATEWAY}/v1/outcrop/pair`, { data: { name: 'stranger' } })).json()
  const row = panel.getByTestId('pair-request').filter({ hasText: 'stranger' })
  await row.getByRole('button', { name: 'Reject' }).click()
  await expect(row).toHaveCount(0)
  const told = await request.post(`${GATEWAY}/v1/outcrop/pair/collect`, { data: { id: d.id, secret: d.secret } })
  expect(told.status()).toBe(410)
  expect((await told.json()).status).toBe('rejected')
})

test('the Connect page says how apps reach the API over HTTPS', async ({ page, request }) => {
  // the dev stack's gateway has no HTTPS port, and says so
  const real = await (await consoleApi(request, 'GET', '/api/connect/https')).json()
  expect(real.port).toBeNull()
  await page.goto('/connect')
  await expect(page.getByTestId('https-panel')).toContainText("This server's API has no HTTPS port")
  // a server with one: the port, the CA's fingerprint in groups of four, and where the CA is
  const fp = Array.from({ length: 32 }, (_, i) => (i * 7 + 3).toString(16).padStart(2, '0').toUpperCase().slice(-2)).join(':')
  await page.route('**/api/connect/https', (route) =>
    route.fulfill({ json: { port: 8443, ca: '/v1/outcrop/ca.crt', ca_sha256: fp, ca_from: 'console', startos: false } }),
  )
  await page.reload()
  const panel = page.getByTestId('https-panel')
  await expect(panel).toContainText('port 8443')
  const shown = (await panel.getByTestId('https-fingerprint').innerText()).replace(/\s+/g, ':')
  expect(shown).toBe(fp)
  await expect(panel.getByRole('link', { name: /\/v1\/outcrop\/ca\.crt$/ })).toBeVisible()
})
