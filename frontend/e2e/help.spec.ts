import { expect, test, type Browser, type Page } from '@playwright/test'

// In-app help: the Help page (#/help) shows what the server's index gives
// the user's role, the search opens a section, the Help button of a
// Settings page opens the help panel, and the setup warnings show on their
// pages with a button that opens their help or goes to their setting.

// Within the default password policy (#245): nothing from the usernames.
const tempPassword = 'Lantern-Orbit-temp-58!'
const newPassword = 'Tagus-River-new-73!'

type Created = { id: number }

async function post<T = Created>(page: Page, path: string, data: unknown): Promise<T> {
  const response = await page.request.post(path, { data })
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}

/** A local user with the No Access role, signed in in its own context. */
async function signInWithoutCapabilities(page: Page, browser: Browser) {
  const roles: { id: number; name: string }[] = await (await page.request.get('/roles')).json()
  const noAccess = roles.find((role) => role.name === 'No Access')
  const username = `e2e-help-${Date.now()}`
  const user = await post(page, '/users', { username, password: tempPassword, role_id: noAccess?.id })
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  const userPage = await context.newPage()
  await userPage.goto('/#/login')
  await userPage.getByLabel('Username').fill(username)
  await userPage.getByLabel('Password').fill(tempPassword)
  await userPage.getByRole('button', { name: 'Sign in' }).click()
  await expect(userPage).toHaveURL(/#\/change-password$/)
  await userPage.getByLabel('Current (temporary) password').fill(tempPassword)
  await userPage.getByLabel('New password').fill(newPassword)
  await userPage.getByRole('button', { name: 'Save' }).click()
  await expect(userPage).toHaveURL(/#\/viewer$/)
  return {
    userPage,
    cleanUp: async () => {
      await context.close()
      expect((await page.request.delete(`/users/${user.id}`)).ok()).toBeTruthy()
    },
  }
}

const contents = (page: Page) => page.getByRole('navigation', { name: 'Help contents' })

test('help: the user menu opens Help, a user without capabilities sees only what is for everyone', async ({
  page,
  browser,
}) => {
  const { userPage, cleanUp } = await signInWithoutCapabilities(page, browser)
  try {
    await userPage.getByRole('button', { name: /^User menu/ }).click()
    const menu = userPage.getByRole('menu', { name: 'User menu' })
    await expect(menu.getByRole('menuitem')).toHaveText(['My profile', 'Help', 'Log out'])
    await menu.getByRole('menuitem', { name: 'Help' }).click()

    // #/help opens the first section of the index.
    await expect(userPage).toHaveURL(/#\/help\/user-guide$/)
    await expect(userPage.getByRole('heading', { level: 1, name: 'User guide' })).toBeVisible()
    const index = contents(userPage)
    await expect(index.getByText('Using PerchTail', { exact: true })).toBeVisible()
    // Nothing for administrators: the server leaves it out of the index.
    await expect(index.getByText('Administration', { exact: true })).toHaveCount(0)
    await expect(index.getByText('Security', { exact: true })).toHaveCount(0)
    await expect(index.getByRole('button', { name: 'Administrator guide' })).toHaveCount(0)
    await expect(index.getByRole('link', { name: 'User guide' })).toHaveAttribute('aria-current', 'page')

    // A section of the administrator guide asked for directly isn't there.
    await userPage.goto('/#/help/admin-guide/users')
    await expect(userPage.getByText("This help section isn't available.")).toBeVisible()
    await userPage.getByRole('link', { name: 'Go to the start of Help' }).click()
    await expect(userPage).toHaveURL(/#\/help\/user-guide$/)
  } finally {
    await cleanUp()
  }
})

test('help: a super admin sees the four groups, opens and closes a document, and pages through', async ({
  page,
}) => {
  await page.goto('/#/help')
  await expect(page).toHaveURL(/#\/help\/user-guide$/)
  const index = contents(page)
  for (const group of ['Using PerchTail', 'Administration', 'Security', 'Operation']) {
    await expect(index.getByText(group, { exact: true })).toBeVisible()
  }

  // The open section's document is open; another opens and closes.
  const admin = index.getByRole('button', { name: 'Administrator guide' })
  await expect(admin).toHaveAttribute('aria-expanded', 'false')
  await admin.click()
  await expect(admin).toHaveAttribute('aria-expanded', 'true')
  await index.getByRole('link', { name: 'Users', exact: true }).click()
  await expect(page).toHaveURL(/#\/help\/admin-guide\/users$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toBeVisible()
  await expect(index.getByRole('link', { name: 'Users', exact: true })).toHaveAttribute('aria-current', 'page')

  const pager = page.getByRole('navigation', { name: 'Previous and next sections' })
  await pager.getByRole('link', { name: /^Next/ }).click()
  await expect(page).toHaveURL(/#\/help\/admin-guide\/access-review$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Access review' })).toBeVisible()

  await admin.click()
  await expect(admin).toHaveAttribute('aria-expanded', 'false')
  await expect(index.getByRole('link', { name: 'Users', exact: true })).toHaveCount(0)
})

test('help: an anchor scrolls to its heading and focuses it', async ({ page }) => {
  await page.goto('/#/help/admin-guide/temporary-access')
  await expect(page.getByRole('heading', { level: 1, name: 'Roles and capabilities' })).toBeVisible()
  await expect(page.getByRole('heading', { level: 3, name: 'Temporary access' })).toBeFocused()
})

test('help: the search finds a section and opens it, the focus staying in the field', async ({ page }) => {
  await page.goto('/#/help')
  await expect(page.getByRole('heading', { level: 1, name: 'User guide' })).toBeVisible()
  const search = page.getByRole('searchbox', { name: 'Search help' })
  await search.fill('t')
  await expect(page.getByRole('list', { name: 'Search results' })).toHaveCount(0)
  await search.fill('two-factor')
  const results = page.getByRole('list', { name: 'Search results' })
  await expect(results.getByRole('link').first()).toBeVisible()
  await expect(page.getByRole('status')).toContainText('found')

  // Enter opens the first result without taking the focus from the field.
  const first = (await results.getByRole('link').first().locator('.result-title').textContent()) ?? ''
  await search.press('Enter')
  await expect(page.getByRole('heading', { level: 1, name: first.trim() })).toBeVisible()
  await expect(search).toBeFocused()

  // A click on a result opens it too.
  await search.fill('NEW_CREDENTIAL_ENCRYPTION_KEY prompt')
  const rotate = results.getByRole('link', { name: /Running it/ })
  await expect(rotate).toBeVisible()
  await rotate.click()
  await expect(page).toHaveURL(/#\/help\/credential-key-rotation\/running-it$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Running it' })).toBeVisible()
})

test('help: below 800 px the contents sit above the page and fold away', async ({ page }) => {
  await page.setViewportSize({ width: 600, height: 800 })
  await page.goto('/#/help/user-guide/tail')
  await expect(page.getByRole('heading', { level: 1, name: 'Tail' })).toBeVisible()
  const toggle = page.getByRole('button', { name: 'Contents' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(contents(page)).toBeHidden()
  await toggle.click()
  await expect(contents(page)).toBeVisible()
  await contents(page).getByRole('link', { name: 'Downloads' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Downloads' })).toBeVisible()
  await expect(contents(page)).toBeHidden()
})

test('help: the Help button of Settings -> Groups opens the panel, Open in Help opens the page in a new tab', async ({
  page,
}) => {
  await page.goto('/#/settings/groups')
  await expect(page.getByRole('heading', { level: 1, name: 'Groups' })).toBeVisible()
  const help = page.getByRole('button', { name: 'Help', exact: true })
  await help.click()

  const panel = page.getByRole('dialog', { name: 'Roles and capabilities' })
  await expect(panel).toBeVisible()
  await expect(panel.getByRole('heading', { name: "Groups and a user's own grants" })).toBeInViewport()

  // Escape closes it and gives the focus back to the button.
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(help).toBeFocused()

  await help.click()
  await expect(panel).toBeVisible()
  const [helpPage] = await Promise.all([
    page.waitForEvent('popup'),
    panel.getByRole('link', { name: 'Open in Help' }).click(),
  ])
  await expect(helpPage).toHaveURL(/#\/help\/admin-guide\/groups-and-a-users-own-grants$/)
  await expect(helpPage.getByRole('heading', { level: 1, name: 'Roles and capabilities' })).toBeVisible()
  await expect(
    helpPage.getByRole('heading', { level: 3, name: "Groups and a user's own grants" }),
  ).toBeFocused()
  await helpPage.close()
  // The page under the panel stays where it was.
  await expect(page).toHaveURL(/#\/settings\/groups$/)
  await expect(panel).toBeVisible()
})

test('help: the panel over New source follows a link in place and opens Help in a new tab, keeping the form', async ({
  page,
}) => {
  const sourceName = `E2E help form ${Date.now()}`
  await page.goto('/#/settings/sources/new')
  const editor = page.getByRole('dialog', { name: 'New source' })
  await editor.getByLabel('Name', { exact: true }).fill(sourceName)
  await editor.getByLabel('Protocol').selectOption('ssh')
  await editor.getByLabel('Host').fill('logs.example.test')

  const opener = editor.getByRole('button', { name: 'Which protocol to choose' })
  await opener.click()
  const panel = page.getByRole('dialog', { name: 'Choosing how to reach a host' })
  await expect(panel).toBeVisible()

  // A link to another section opens it in the panel, without leaving the page.
  await panel.getByRole('link', { name: 'Moving a WinRM source' }).click()
  const moved = page.getByRole('dialog', { name: 'Moving a WinRM source' })
  await expect(moved).toBeVisible()
  await expect(moved.getByRole('heading', { level: 2, name: 'Moving a WinRM source' })).toBeFocused()
  await expect(page).toHaveURL(/#\/settings\/sources\/new$/)

  // Open in Help opens the Help page in a new tab.
  const [helpPage] = await Promise.all([
    page.waitForEvent('popup'),
    moved.getByRole('link', { name: 'Open in Help' }).click(),
  ])
  await expect(helpPage).toHaveURL(/#\/help\/source-setup\/moving-a-winrm-source$/)
  await expect(helpPage.getByRole('heading', { level: 1, name: 'Moving a WinRM source' })).toBeVisible()
  await helpPage.close()

  // The form is still there, as it was filled in.
  await expect(page).toHaveURL(/#\/settings\/sources\/new$/)
  await page.keyboard.press('Escape')
  await expect(moved).toHaveCount(0)
  await expect(opener).toBeFocused()
  await expect(editor.getByLabel('Name', { exact: true })).toHaveValue(sourceName)
  await expect(editor.getByLabel('Host')).toHaveValue('logs.example.test')
})

test('help: a Settings page whose section the index does not give the user has no Help button', async ({
  page,
}) => {
  // A help index without the configuration guide, as a delegated admin
  // without Manage system settings would get it, and its sections answered
  // with 404.
  await page.route(/\/help$/, async (route) => {
    const response = await route.fetch()
    const index = await response.json()
    for (const group of index.groups) {
      group.documents = group.documents.filter((d: { id: string }) => d.id !== 'configuration')
    }
    await route.fulfill({ response, json: index })
  })
  await page.route(/\/help\/sections\/configuration\//, (route) =>
    route.fulfill({ status: 404, json: { detail: 'Not Found' } }),
  )
  await page.goto('/#/settings/explorer')
  await expect(page.getByRole('heading', { level: 1, name: 'Explorer and limits' })).toBeVisible()
  await page.goto('/#/settings/groups')
  await expect(page.getByRole('button', { name: 'Help', exact: true })).toBeVisible()
  await page.goto('/#/settings/explorer')
  await expect(page.getByRole('heading', { level: 1, name: 'Explorer and limits' })).toBeVisible()
  await expect(page.getByText('Loading…', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Help', exact: true })).toHaveCount(0)
})

test('setup warnings: the WinRM one shows on Sources only, and opens its help', async ({ page }) => {
  const customer = await post(page, '/customers', { name: `E2E Help WinRM ${Date.now()}` })
  const source = await post(page, '/sources', {
    name: `help-winrm-${Date.now()}`,
    protocol: 'winrm',
    host: 'e2e-fake-winrm-host',
    port: 5986,
    base_path: 'C:\\Logs\\e2e-fixture',
    customer_id: customer.id,
  })
  try {
    await page.goto('/#/settings/sources')
    await expect(page.getByRole('heading', { level: 1, name: 'Sources' })).toBeVisible()
    const warning = page.getByTestId('system-warning-winrm_deprecated')
    await expect(warning).toBeVisible()
    await expect(warning).toContainText('WinRM, which is deprecated.')
    await expect(warning).not.toContainText('docs/')
    await warning.getByRole('button', { name: 'How to move' }).click()
    const panel = page.getByRole('dialog', { name: 'Moving a WinRM source' })
    await expect(panel).toBeVisible()
    await panel.getByRole('button', { name: 'Close help' }).click()
    await expect(panel).toHaveCount(0)
    await expect(warning.getByRole('button', { name: 'How to move' })).toBeFocused()

    await page.goto('/#/settings/explorer')
    await expect(page.getByRole('heading', { level: 1, name: 'Explorer and limits' })).toBeVisible()
    await expect(page.getByText('Loading…', { exact: true })).toHaveCount(0)
    await expect(page.getByTestId('system-warning-winrm_deprecated')).toHaveCount(0)
  } finally {
    expect((await page.request.delete(`/sources/${source.id}`)).ok()).toBeTruthy()
    expect((await page.request.delete(`/customers/${customer.id}`)).ok()).toBeTruthy()
  }
})

test('setup warnings: the MFA one shows on Sign-in security only, and goes to the switch', async ({
  page,
}) => {
  // require_mfa_local_accounts is off on the e2e server (mfa-required.spec.ts).
  await page.goto('/#/settings/explorer')
  await expect(page.getByRole('heading', { level: 1, name: 'Explorer and limits' })).toBeVisible()
  await expect(page.getByText('Loading…', { exact: true })).toHaveCount(0)
  await expect(page.getByTestId('system-warning-mfa_local_accounts_off')).toHaveCount(0)
  await page.goto('/#/settings/sources')
  await expect(page.getByRole('heading', { level: 1, name: 'Sources' })).toBeVisible()
  await expect(page.getByTestId('system-warning-mfa_local_accounts_off')).toHaveCount(0)

  await page.goto('/#/settings/sign-in-security')
  const warning = page.getByTestId('system-warning-mfa_local_accounts_off')
  await expect(warning).toBeVisible()
  await warning.getByRole('button', { name: 'Go to the setting' }).click()
  await expect(page.getByLabel('Require MFA for local accounts', { exact: true })).toBeFocused()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})
