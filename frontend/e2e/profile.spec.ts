import { expect, test } from '@playwright/test'

// Must match backend/scripts/run_e2e_server.sh's defaults, as in auth.setup.ts.
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? 'e2e-test-password-123!'

// My profile (#243): name and email, and the sessions list moved from
// Settings -> Sessions. Runs as the seeded admin and puts the profile back.
// Changing the email needs the current password (#244).
test('profile: set name and email, see sessions, old links land here', async ({ page }) => {
  await page.goto('/#/settings/sessions')
  await expect(page).toHaveURL(/#\/profile$/)
  await expect(page.getByRole('heading', { name: 'My profile' })).toBeVisible()

  const sessions = page.locator('section.panel', {
    has: page.getByRole('heading', { name: 'Sessions' }),
  })
  const currentSessionRow = sessions.locator('.session-row', { hasText: 'This device' })
  await expect(currentSessionRow.getByRole('button', { name: 'Log out' })).toBeVisible()

  const email = page.getByLabel('Email', { exact: true })
  const emailPassword = page.getByLabel('Current password, to change your email')
  await expect(emailPassword).toHaveCount(0)

  const name = `E2E Admin ${Date.now()}`
  await page.getByLabel('Display name').fill(name)
  await email.fill(`E2E-${Date.now()}@Example.com`)
  await emailPassword.fill(ADMIN_PASSWORD)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Saved.')).toBeVisible()
  await expect(page.locator('nav .user-menu-name')).toHaveText(name)
  await expect(email).toHaveValue(/^e2e-\d+@example\.com$/)
  await expect(emailPassword).toHaveCount(0)

  await page.reload()
  await expect(page.getByLabel('Display name')).toHaveValue(name)

  // Passes the browser's own check (type=email), not the server's.
  await email.fill('e2e-admin@example')
  await emailPassword.fill(ADMIN_PASSWORD)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Enter a valid email address.')).toBeVisible()

  // Back to how it was, for the other specs.
  await page.getByLabel('Display name').fill('')
  await email.fill('')
  await emailPassword.fill(ADMIN_PASSWORD)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.locator('nav .user-menu-name')).toHaveText(/e2e-admin/)
})

// An item with no highlight has no background of its own.
const NO_HIGHLIGHT = 'rgba(0, 0, 0, 0)'

test('user menu: opened with the mouse no item looks chosen, with Enter the first one does, and arrows move it', async ({
  page,
}) => {
  await page.goto('/#/viewer')
  const button = page.locator('nav').getByRole('button', { name: /^User menu/ })
  const menu = page.getByRole('menu', { name: 'User menu' })
  const items = menu.getByRole('menuitem')
  const backgrounds = () =>
    items.evaluateAll((els) => els.map((el) => getComputedStyle(el).backgroundColor))

  await button.click()
  await expect(menu).toBeVisible()
  await expect(menu).toBeFocused()
  expect(await backgrounds()).toEqual([NO_HIGHLIGHT, NO_HIGHLIGHT, NO_HIGHLIGHT])
  // The pointer highlights an item.
  await items.nth(1).hover()
  expect((await backgrounds())[1]).not.toBe(NO_HIGHLIGHT)
  await page.mouse.move(1, 1)
  expect(await backgrounds()).toEqual([NO_HIGHLIGHT, NO_HIGHLIGHT, NO_HIGHLIGHT])
  // An arrow from there goes to the first item, highlighted.
  await page.keyboard.press('ArrowDown')
  await expect(items.nth(0)).toBeFocused()
  expect((await backgrounds())[0]).not.toBe(NO_HIGHLIGHT)
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(button).toBeFocused()

  // Enter: the first item has the focus and the highlight; arrows move both.
  await page.keyboard.press('Enter')
  await expect(items.nth(0)).toBeFocused()
  expect(await backgrounds()).toEqual([
    expect.not.stringMatching(/^rgba\(0, 0, 0, 0\)$/),
    NO_HIGHLIGHT,
    NO_HIGHLIGHT,
  ])
  await page.keyboard.press('ArrowDown')
  await expect(items.nth(1)).toBeFocused()
  const moved = await backgrounds()
  expect(moved[0]).toBe(NO_HIGHLIGHT)
  expect(moved[1]).not.toBe(NO_HIGHLIGHT)
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowUp')
  await expect(items.nth(2)).toBeFocused()
  await page.keyboard.press('Escape')
})

test('user menu: opens from the keyboard, goes to My profile, closes on Escape', async ({ page }) => {
  await page.goto('/#/viewer')
  const button = page.locator('nav').getByRole('button', { name: /^User menu/ })
  await expect(button).toHaveAttribute('aria-expanded', 'false')
  await button.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('menuitem', { name: 'My profile' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(page.getByRole('menuitem', { name: 'Help' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(page.getByRole('menuitem', { name: 'Log out' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(button).toBeFocused()

  await button.click()
  await page.getByRole('menuitem', { name: 'My profile' }).click()
  await expect(page).toHaveURL(/#\/profile$/)
  await expect(page.getByRole('menu')).toHaveCount(0)
  // A click outside closes it.
  await button.click()
  await page.getByRole('heading', { name: 'My profile' }).click()
  await expect(page.getByRole('menu')).toHaveCount(0)
})
