import { expect, test, type Page } from '@playwright/test'
import { confirmPopup } from './popups'

// Alerts are off on a new install, as the e2e backend is: each test turns
// them on and leaves them off again.
const setAlerts = async (page: Page, on: boolean) => {
  const response = await page.request.patch('/system-settings', { data: { alerts_enabled: on } })
  expect(response.ok(), await response.text()).toBeTruthy()
}
test.beforeEach(async ({ page }) => setAlerts(page, true))
test.afterEach(async ({ page }) => setAlerts(page, false))

// example.com resolves to a real, public, non-loopback/non-private address
// so app/webhook_safety.py's SSRF guard (checked at alert-create time)
// accepts it -- a reserved-TLD host like ".invalid" would fail DNS
// resolution and get rejected right at creation, before there'd be
// anything to click "Test" on.
const alertName = `E2E Alert ${Date.now()}`

test('alerts: create, edit, test webhook, toggle enabled, delete', async ({ page }) => {
  await page.goto('/#/alerts')
  await page.getByRole('button', { name: '+ New alert' }).click()

  await page.getByLabel('Name').fill(alertName)
  // An invalid RE2 regex is refused with the backend's reason.
  await page.getByLabel('Query').fill('(unclosed')
  await page.getByLabel('Regular expression').check()
  // Leave Watch as "Every source I can view" -- doesn't depend on any
  // other spec's transient sources existing.
  await expect(page.getByLabel('Watch')).toHaveValue('')
  await expect(page.getByLabel('Files')).toHaveValue('**/*.log')
  await page.getByLabel('Webhook URL').fill('https://example.com/e2e-webhook-test')
  await page.getByRole('button', { name: 'Create alert' }).click()
  await expect(page.locator('.alert-form .error')).toContainText(/invalid regex/i)

  await page.getByLabel('Regular expression').uncheck()
  await page.getByLabel('Query').fill('connection refused')
  await page.getByRole('button', { name: 'Create alert' }).click()

  const row = page.locator('.alert-row', { hasText: alertName })
  await expect(row).toBeVisible()
  await expect(row.locator('.query')).toHaveText('connection refused')
  await expect(row).toContainText('Every source you can view')
  await expect(row).toContainText('**/*.log')
  // The webhook URL is stored encrypted and only its host is shown.
  await expect(row).toContainText('https://example.com/…')
  await expect(row).not.toContainText('e2e-webhook-test')

  await row.getByRole('button', { name: 'Edit' }).click()
  // Left empty, the stored URL is kept.
  await expect(page.getByLabel('Webhook URL')).toHaveValue('')
  await page.getByLabel('Files').fill('**/*.txt')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.locator('.alert-row', { hasText: alertName })).toContainText('**/*.txt')

  await row.getByRole('button', { name: 'Test' }).click()
  await expect(row.getByText(/Sent ✓|Failed/)).toBeVisible({ timeout: 15_000 })

  const enabledCheckbox = row.locator('input[type=checkbox]')
  await expect(enabledCheckbox).toBeChecked()
  // Clicking the wrapping <label class="switch"> (not the <input> directly,
  // which the sibling track span visually covers) -- see roles.spec.ts.
  await row.locator('label.switch').click()
  await expect(page.locator('.alert-row', { hasText: alertName }).locator('input[type=checkbox]')).not.toBeChecked()

  await page.locator('.alert-row', { hasText: alertName }).getByRole('button', { name: 'Delete' }).click()
  await confirmPopup(page, 'Delete')
  await expect(page.locator('.alert-row', { hasText: alertName })).toHaveCount(0)
})

test('alerts: an http:// webhook is refused, and an old one is flagged in the list', async ({
  page,
}) => {
  await page.goto('/#/alerts')
  await page.getByRole('button', { name: '+ New alert' }).click()
  await page.getByLabel('Name').fill(`${alertName} plain`)
  await page.getByLabel('Query').fill('connection refused')
  await page.getByLabel('Webhook URL').fill('http://example.com/e2e-webhook-test')
  await page.getByRole('button', { name: 'Create alert' }).click()
  await expect(page.locator('.alert-form .error')).toContainText('must start with https://')

  // An alert saved with http:// before https:// was required: no API makes
  // one any more, so the list answer is stood in for.
  await page.route('**/alerts', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    await route.fulfill({
      json: [
        {
          id: 999999,
          name: 'Old plain alert',
          query: 'refused',
          regex: false,
          source_id: null,
          folder_id: null,
          customer_id: null,
          file_glob: '**/*.log',
          webhook_url_masked: 'http://example.com/…',
          webhook_insecure: true,
          enabled: true,
          last_checked_at: null,
          last_fired_at: null,
          failed_deliveries: 0,
          last_error: null,
        },
      ],
    })
  })
  await page.reload()
  const row = page.locator('.alert-row', { hasText: 'Old plain alert' })
  await expect(row.locator('.insecure-warning')).toContainText("aren't encrypted")
})

test('alerts: a super admin turns them off, the menu goes and the page says so', async ({ page }) => {
  const mainNav = page.locator('main > nav')
  await page.goto('/#/settings/alerts')
  await expect(page.getByRole('heading', { level: 1, name: 'Alerts' })).toBeVisible()
  await expect(mainNav.getByRole('link', { name: 'Alerts' })).toBeVisible()
  const toggle = page.getByLabel('Allow alerts', { exact: true })
  await expect(toggle).toBeChecked()
  await expect(page.getByLabel('Alert check interval in seconds')).toBeVisible()

  await page.locator('label.switch', { has: toggle }).click()
  await expect(page.getByRole('dialog', { name: 'Turn off alerts' })).toContainText(
    'pending webhook calls are dropped',
  )
  await confirmPopup(page, 'Turn off')
  await expect(toggle).not.toBeChecked()
  await expect(page.getByLabel('Alert check interval in seconds')).toHaveCount(0)
  await expect(page.getByText(/Existing alerts are paused/)).toBeVisible()
  await expect(mainNav.getByRole('link', { name: 'Alerts' })).toHaveCount(0)

  // The page itself, bookmarked or typed, says so without asking for alerts.
  const asked: string[] = []
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/alerts')) asked.push(request.url())
  })
  await page.goto('/#/alerts')
  await expect(page.getByText('Alerts are turned off.')).toBeVisible()
  await expect(page.getByRole('button', { name: '+ New alert' })).toHaveCount(0)
  expect(asked).toEqual([])
})

test("alerts: a user without manage_alerts doesn't see the menu or the page", async ({ page }) => {
  await page.route(/\/auth\/me$/, async (route) => {
    const response = await route.fetch()
    const user = await response.json()
    await route.fulfill({
      response,
      json: { ...user, is_super_admin: false, global_capabilities: ['view_audit_log'] },
    })
  })
  const asked: string[] = []
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/alerts')) asked.push(request.url())
  })
  await page.goto('/#/viewer')
  const mainNav = page.locator('main > nav')
  await expect(mainNav.getByRole('link', { name: 'Viewer' })).toBeVisible()
  await expect(mainNav.getByRole('link', { name: 'Alerts' })).toHaveCount(0)
  await page.goto('/#/alerts')
  await expect(page.getByText("You can't use alerts.")).toBeVisible()
  expect(asked).toEqual([])
})
