import { expect, test, type Browser, type Page } from '@playwright/test'
import { confirmPopup } from './popups'
import { setUpMfa } from './totp'

// Settings -> Groups and Temporary access (#246, #247): a group made in the
// UI gives its member a source, the user's access popup explains why, and
// temporary access shows in the member's profile until it is revoked.

// Within the default password policy (#245): nothing from the usernames.
const tempPassword = 'Lantern-Orbit-temp-58!'
const newPassword = 'Tagus-River-new-73!'

type Created = { id: number }

async function post<T = Created>(page: Page, path: string, data: unknown): Promise<T> {
  const response = await page.request.post(path, { data })
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}

async function remove(page: Page, path: string) {
  const response = await page.request.delete(path)
  expect(response.ok(), await response.text()).toBeTruthy()
}

/** A customer with one source, and a local user with the No Access role
 * (as the seeded super admin). */
async function setUp(page: Page, label: string) {
  const stamp = `${label} ${Date.now()}`
  const customerName = `E2E Groups ${stamp}`
  const customer = await post(page, '/customers', { name: customerName })
  const sourceName = `groups-${label}-${Date.now()}`
  const source = await post(page, '/sources', {
    name: sourceName,
    protocol: 'ssh',
    host: 'groups.invalid',
    port: 22,
    base_path: '/var/log',
    customer_id: customer.id,
  })
  const roles: { id: number; name: string }[] = await (await page.request.get('/roles')).json()
  const noAccess = roles.find((role) => role.name === 'No Access')
  expect(noAccess).toBeDefined()
  const username = `e2e-groups-${label}-${Date.now()}`
  const user = await post(page, '/users', { username, password: tempPassword, role_id: noAccess?.id })
  return { stamp, customer, customerName, source, sourceName, user, username, roleId: noAccess?.id }
}

async function tearDown(page: Page, made: Awaited<ReturnType<typeof setUp>>) {
  await remove(page, `/users/${made.user.id}`)
  await remove(page, `/sources/${made.source.id}`)
  await remove(page, `/customers/${made.customer.id}`)
}

/** Signs in as `username` in its own browser context and clears the forced
 * password change. */
async function signIn(browser: Browser, username: string): Promise<Page> {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  const page = await context.newPage()
  await page.goto('/#/login')
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Password').fill(tempPassword)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(/#\/change-password$/)
  await page.getByLabel('Current (temporary) password').fill(tempPassword)
  await page.getByLabel('New password').fill(newPassword)
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page).toHaveURL(/#\/viewer$/)
  return page
}

/** The names of the sources `page`'s user reaches. */
async function sourceNames(page: Page): Promise<string[]> {
  const response = await page.request.get('/sources')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { name: string }[]).map((source) => source.name)
}

test('groups: a group made in the UI gives its member a source, explained on the user', async ({
  page,
  browser,
}) => {
  const made = await setUp(page, 'member')
  const groupName = `E2E Group ${made.stamp}`
  const userPage = await signIn(browser, made.username)
  try {
    expect(await sourceNames(userPage)).not.toContain(made.sourceName)

    await page.goto('/#/settings/groups')
    await expect(page.getByRole('heading', { level: 1, name: 'Groups' })).toBeVisible()
    await page.getByRole('button', { name: '+ New group' }).click()
    const newDialog = page.getByRole('dialog', { name: 'New group' })
    await newDialog.getByLabel('Name', { exact: true }).fill(groupName)
    await newDialog.getByRole('button', { name: 'Save' }).click()
    await expect(page).toHaveURL(/#\/settings\/groups\/\d+$/)

    const editor = page.getByRole('dialog', { name: 'Edit group' })
    await expect(editor.getByText('No members yet.')).toBeVisible()
    // The member is found by typing part of their name.
    const picker = editor.getByRole('combobox', { name: 'User to add' })
    await picker.fill(`groups-member-${made.username.split('-').pop()}`)
    const results = editor.getByRole('listbox', { name: 'User to add: results' })
    await expect(results.getByRole('option')).toHaveCount(1)
    await picker.press('ArrowDown')
    await picker.press('Enter')
    await expect(picker).toHaveValue(made.username)
    await expect(results).toBeHidden()
    await editor.getByRole('button', { name: 'Add member' }).click()
    const memberRow = editor.getByRole('row', { name: new RegExp(made.username) })
    await expect(memberRow.getByText('By hand', { exact: true })).toBeVisible()

    // A grant on the customer, with the same editor as roles.
    const addGrant = editor.locator('.add-grant')
    await addGrant.getByLabel('Grant scope type').selectOption('customer')
    await addGrant.getByLabel('Grant target').selectOption({ label: made.customerName })
    await addGrant.getByLabel('Grant View', { exact: true }).check()
    await addGrant.getByRole('button', { name: 'Add grant' }).click()
    await expect(editor.getByRole('row', { name: new RegExp(made.customerName) })).toBeVisible()

    // The member reaches the source now.
    expect(await sourceNames(userPage)).toContain(made.sourceName)

    // The user's access: the group, and why they see the source.
    await page.goto('/#/settings/users')
    await page.getByRole('row', { name: new RegExp(made.username) }).getByRole('button', { name: 'Access' }).click()
    const access = page.getByRole('dialog', { name: `Access of ${made.username}` })
    await expect(access.getByText(groupName, { exact: true })).toBeVisible()
    await access.getByLabel('Source to explain').selectOption({ label: made.sourceName })
    await access.getByRole('button', { name: 'Explain' }).click()
    const explanation = access.getByTestId('access-explanation')
    await expect(explanation).toContainText('View')
    await expect(explanation).toContainText(`Group ${groupName}: Customer ${made.customerName}`)
    await access.getByRole('button', { name: 'Done' }).click()
    await expect(access).toHaveCount(0)

    // My profile lists the group.
    await userPage.goto('/#/profile')
    await expect(userPage.getByTestId('my-groups')).toContainText(groupName)

    // Deleting the group takes the source away.
    await page.goto('/#/settings/groups')
    await page.getByRole('row', { name: new RegExp(groupName) }).getByRole('button', { name: 'Delete' }).click()
    await confirmPopup(page, 'Delete')
    await expect(page.getByRole('row', { name: new RegExp(groupName) })).toHaveCount(0)
    expect(await sourceNames(userPage)).not.toContain(made.sourceName)
  } finally {
    await userPage.context().close()
    await tearDown(page, made)
  }
})

test('temporary access: given in the UI, shown in the profile, revoked and gone', async ({ page, browser }) => {
  const made = await setUp(page, 'temporary')
  const userPage = await signIn(browser, made.username)
  const reason = `INC-${Date.now()}`
  try {
    // Off on a new install: a super admin turns it on in Sign-in security.
    await page.goto('/#/settings/sign-in-security')
    const toggle = page.getByLabel('Allow temporary access', { exact: true })
    await expect(toggle).toBeVisible()
    if (!(await toggle.isChecked())) {
      const saved = page.waitForResponse(
        (res) => res.request().method() === 'PATCH' && res.url().endsWith('/system-settings'),
      )
      await page.locator('label.switch', { has: toggle }).click()
      expect((await saved).ok()).toBeTruthy()
      await expect(toggle).toBeChecked()
    }

    await page.goto('/#/settings/temporary-access')
    await expect(page.getByRole('heading', { level: 1, name: 'Temporary access' })).toBeVisible()
    await page.getByRole('button', { name: '+ Grant temporary access' }).click()
    const dialog = page.getByRole('dialog', { name: 'Grant temporary access' })
    await dialog.getByRole('combobox', { name: 'User', exact: true }).fill(made.username)
    await dialog.getByRole('listbox', { name: 'User: results' }).getByRole('option', { name: made.username }).click()
    await dialog.getByRole('combobox', { name: 'Scope', exact: true }).selectOption('customer')
    await dialog.getByRole('combobox', { name: 'Target', exact: true }).selectOption({ label: made.customerName })
    await dialog.getByLabel('Reason').fill(reason)
    // The end is sent in UTC.
    const request = page.waitForRequest((req) => req.method() === 'POST' && req.url().endsWith('/temporary-access'))
    await dialog.getByRole('button', { name: 'Grant', exact: true }).click()
    const body = (await request).postDataJSON()
    expect(body).toMatchObject({ user_id: made.user.id, scope_type: 'customer', capabilities: ['view'], reason })
    expect(body.expires_at).toMatch(/Z$/)
    await expect(dialog).toHaveCount(0)
    const row = page.getByRole('row', { name: new RegExp(reason) })
    await expect(row).toContainText(made.username)
    await expect(row).toContainText(`Customer ${made.customerName}`)

    // The user holds it, and sees it in their profile.
    expect(await sourceNames(userPage)).toContain(made.sourceName)
    await userPage.goto('/#/profile')
    const mine = userPage.getByTestId('my-temporary-access')
    await expect(mine).toContainText(made.customerName)
    await expect(mine).toContainText(reason)

    // Revoked, it gives nothing more.
    await row.getByRole('button', { name: 'Revoke' }).click()
    await confirmPopup(page, 'Revoke')
    await expect(page.getByRole('row', { name: new RegExp(reason) })).toHaveCount(0)
    expect(await sourceNames(userPage)).not.toContain(made.sourceName)
    await userPage.reload()
    await expect(userPage.getByTestId('my-temporary-access')).toContainText('You hold no temporary access.')
  } finally {
    await userPage.context().close()
    await page.request.patch('/system-settings', { data: { temporary_access_enabled: false } })
    await tearDown(page, made)
  }
})

test("a user's access: beyond a delegated admin's authority, only the refusal is shown", async ({
  page,
  browser,
}) => {
  const made = await setUp(page, 'beyond')
  // The delegated admin: Manage users, and View on the first customer only.
  const admin = await post<{ id: number; name: string }>(page, '/roles', {
    name: `E2E Groups admin ${made.stamp}`,
    global_capabilities: ['manage_users'],
  })
  await post(page, `/roles/${admin.id}/grants`, {
    scope_type: 'customer',
    scope_id: made.customer.id,
    capabilities: ['view'],
  })
  const adminName = `e2e-groups-admin-${Date.now()}`
  const adminUser = await post(page, '/users', { username: adminName, password: tempPassword, role_id: admin.id })
  // The target: a role with View on another customer, beyond that authority.
  const other = await post(page, '/customers', { name: `E2E Groups other ${made.stamp}` })
  const beyond = await post(page, '/roles', { name: `E2E Groups beyond ${made.stamp}`, global_capabilities: [] })
  await post(page, `/roles/${beyond.id}/grants`, {
    scope_type: 'customer',
    scope_id: other.id,
    capabilities: ['view'],
  })
  const targetName = `e2e-groups-target-${Date.now()}`
  const target = await post(page, '/users', { username: targetName, password: tempPassword, role_id: beyond.id })

  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  const adminPage = await context.newPage()
  try {
    await adminPage.goto('/#/login')
    await adminPage.getByLabel('Username').fill(adminName)
    await adminPage.getByLabel('Password').fill(tempPassword)
    await adminPage.getByRole('button', { name: 'Sign in' }).click()
    await expect(adminPage).toHaveURL(/#\/change-password$/)
    await adminPage.getByLabel('Current (temporary) password').fill(tempPassword)
    await adminPage.getByLabel('New password').fill(newPassword)
    await adminPage.getByRole('button', { name: 'Save' }).click()
    // A global capability requires two-factor authentication.
    await expect(adminPage).toHaveURL(/#\/setup-mfa$/)
    await setUpMfa(adminPage, newPassword)
    await expect(adminPage).toHaveURL(/#\/viewer$/)

    await adminPage.goto('/#/settings/users')
    await adminPage
      .getByRole('row', { name: new RegExp(targetName) })
      .getByRole('button', { name: 'Access' })
      .click()
    const access = adminPage.getByRole('dialog', { name: `Access of ${targetName}` })
    await expect(access.getByRole('alert')).toBeVisible()
    await expect(access.getByText('In no group.')).toHaveCount(0)
    await expect(access.getByText('No temporary access.')).toHaveCount(0)
    await expect(access.getByRole('heading', { name: 'Groups', exact: true })).toHaveCount(0)
    await expect(access.getByRole('combobox')).toHaveCount(0)
    await expect(access.getByRole('button', { name: 'Explain' })).toHaveCount(0)
    await access.getByRole('button', { name: 'Done' }).click()
    await expect(access).toHaveCount(0)
  } finally {
    await context.close()
    await remove(page, `/users/${target.id}`)
    await remove(page, `/users/${adminUser.id}`)
    await remove(page, `/customers/${other.id}`)
    await tearDown(page, made)
  }
})

test('temporary access: turned off, the page says so and offers no grant', async ({ page }) => {
  const response = await page.request.patch('/system-settings', { data: { temporary_access_enabled: false } })
  expect(response.ok()).toBeTruthy()
  await page.goto('/#/settings/temporary-access')
  await expect(page.getByText('Giving temporary access is turned off.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Settings → Sign-in security' })).toBeVisible()
  await expect(page.getByRole('button', { name: '+ Grant temporary access' })).toHaveCount(0)
})

test('temporary access: turning it off revokes only the ones left ticked', async ({ page }) => {
  const made = await setUp(page, 'disable')
  const second = await post(page, '/users', {
    username: `${made.username}-b`,
    password: tempPassword,
    role_id: made.roleId,
  })
  try {
    expect((await page.request.patch('/system-settings', { data: { temporary_access_enabled: true } })).ok()).toBeTruthy()
    const expires = new Date(Date.now() + 3600_000).toISOString()
    const grant = (userId: number, reason: string) =>
      post(page, '/temporary-access', {
        user_id: userId,
        scope_type: 'customer',
        scope_id: made.customer.id,
        capabilities: ['view'],
        expires_at: expires,
        reason,
      })
    const kept = await grant(second.id, `keep-${made.stamp}`)
    await grant(made.user.id, `revoke-${made.stamp}`)

    await page.goto('/#/settings/sign-in-security')
    const toggle = page.getByLabel('Allow temporary access', { exact: true })
    await expect(toggle).toBeChecked()
    await page.locator('label.switch', { has: toggle }).click()
    const dialog = page.getByRole('dialog', { name: 'Turn off temporary access' })
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Select none' }).click()
    await expect(dialog.getByText(/^0 of \d+ to revoke$/)).toBeVisible()
    await dialog.getByRole('button', { name: 'Select all' }).click()
    // Untick the one to keep.
    await dialog.getByRole('row', { name: new RegExp(`keep-${made.stamp}`) }).getByRole('checkbox').uncheck()
    const request = page.waitForRequest((req) => req.method() === 'PATCH' && req.url().endsWith('/system-settings'))
    await dialog.getByRole('button', { name: /^Turn off/ }).click()
    const body = (await request).postDataJSON()
    expect(body.temporary_access_enabled).toBe(false)
    expect(body.revoke_temporary_grant_ids).not.toContain(kept.id)
    await expect(dialog).toHaveCount(0)
    await expect(toggle).not.toBeChecked()

    const left: { id: number; reason: string }[] = await (await page.request.get('/temporary-access')).json()
    expect(left.map((g) => g.id)).toContain(kept.id)
    expect(left.some((g) => g.reason === `revoke-${made.stamp}`)).toBe(false)
    await remove(page, `/temporary-access/${kept.id}`)
  } finally {
    await page.request.patch('/system-settings', { data: { temporary_access_enabled: false } })
    await remove(page, `/users/${second.id}`)
    await tearDown(page, made)
  }
})
