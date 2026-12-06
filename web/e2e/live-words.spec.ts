import { test } from '@playwright/test'
import { chat, consoleApi, devTokens, expect, PASSWORD } from './helpers'

// The header's indicator and its peek (internal plan §3.2), and live words on the Overview (§3.1).

test('the indicator opens a short view of now, closes with Escape, and gives focus back', async ({ page }) => {
  await page.goto('/requests')
  const ind = page.getByTestId('indicator')
  await expect(ind).toBeVisible()
  await ind.focus()
  await page.keyboard.press('Enter')
  const peek = page.locator('[data-peek]')
  await expect(peek).toBeVisible()
  await expect(peek.getByRole('link', { name: /Open the Overview/ })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(peek).toBeHidden()
  await expect(ind).toBeFocused()
  await expect(page).toHaveTitle(/Outcrop/)
})

test('a token shown live puts its answer on the Overview as it is written; without the option only its name', async ({ page, request }) => {
  test.setTimeout(120_000)
  const tok = devTokens()['laptop']
  const list = await (await consoleApi(page.request, 'GET', '/api/tokens')).json()
  const laptop = list.find((t: { name: string }) => t.name === 'laptop')
  const patch = (on: boolean) => consoleApi(page.request, 'PATCH', `/api/tokens/${laptop.id}`, { live_words: on })
  let r = await patch(true)
  if (r.status() === 403) {
    // turning it on asks for the password again
    await consoleApi(page.request, 'POST', '/api/auth/reauth', { password: PASSWORD })
    r = await patch(true)
  }
  expect(r.status()).toBe(200)
  try {
    await page.goto('/')
    const surface = page.locator('[data-words]')
    await expect(surface).toBeVisible()
    const asked = chat(request, tok, { stream: true, words: 40, ua: 'claude-cli/2.1.0 (external, cli)' })
    // the fake engine writes its answer in words: they arrive while it writes, and stay once it is done
    await expect(surface.locator('.words-caret, .italic')).toBeVisible({ timeout: 60_000 })
    expect(await asked).toBe(200)
    await expect(surface).toContainText(/answered/, { timeout: 20_000 })
  } finally {
    await patch(false)
  }
  // without the option: the app's name only, never its words
  const asked = chat(request, tok, { stream: true, words: 400, ua: 'claude-cli/2.1.0 (external, cli)' })
  await expect(page.locator('[data-words]')).toContainText(/A request from|Reading/, { timeout: 60_000 })
  expect(await asked).toBe(200)
})
