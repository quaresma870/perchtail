import { expect, test } from '@playwright/test'
import { confirmPopup } from './popups'

// No real WinRM target is available in CI or this dev sandbox (that needs
// an actual Windows host) -- run_e2e_server.sh wires in
// backend/app/testing/fake_winrm.py instead, which serves a small
// in-memory fixture "filesystem" from behind the real winrm.py collector
// code. FIXTURE_ROOT here must match that module's FIXTURE_ROOT exactly.
// sources-ssh.spec.ts and sources-smb.spec.ts already cover raw-paste mode
// and last-match-wins against real protocol servers, so this one just
// confirms WinRM sources work end to end through the same UI.
const sourceName = `E2E WinRM Source ${Date.now()}`
const FIXTURE_ROOT = 'C:\\Logs\\e2e-fixture'

test('WinRM source: create, add rule, browse over the mocked connector, delete', async ({
  page,
}) => {
  await page.goto('/#/settings/sources/new')
  await page.getByLabel('Name', { exact: true }).fill(sourceName)
  // The editor is a popup over the sources list, which has its own Protocol filter (#302).
  await page.getByRole('dialog').getByLabel('Protocol').selectOption('winrm')
  await page.getByLabel('Host').fill('e2e-fake-winrm-host')
  await page.getByLabel('Base path').fill(FIXTURE_ROOT)
  await page.getByLabel('Username').fill('svc')
  await page.getByLabel('Password', { exact: true }).fill('unused-fake-connector-ignores-this')
  await page.getByRole('button', { name: 'Save' }).click()

  await expect(page).toHaveURL(/#\/settings\/sources\/\d+$/)
  const sourceId = Number(page.url().split('/').pop())

  const addRow = page.locator('.rule-editor .add-row')
  await addRow.getByRole('combobox').selectOption('include')
  await addRow.getByPlaceholder('**/*.log or re:^access.*\\.log$').fill('**/*.log')
  await addRow.getByRole('button', { name: 'Add rule' }).click()
  await expect(page.locator('.rule-row')).toHaveCount(1)

  await page.goto(`/#/viewer/${sourceId}`)
  await expect(page.getByRole('button', { name: 'hello.log' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'other.log' })).toBeVisible()
  await page.getByRole('button', { name: 'hello.log' }).click()
  await expect(page.locator('.cm-content')).toContainText('winrm hello world log line 1')

  await page.goto('/#/settings/sources')
  // Deprecated, but listed like any other source (WinRM keeps working in 1.x).
  await expect(
    page.getByRole('row', { name: new RegExp(sourceName) }).getByTestId('protocol-deprecated'),
  ).toHaveText('deprecated')
  await page
    .getByRole('row', { name: new RegExp(sourceName) })
    .getByRole('button', { name: 'Delete' })
    .click()
  await confirmPopup(page, 'Delete')
  await expect(page.getByRole('row', { name: new RegExp(sourceName) })).toHaveCount(0)
})

test('WinRM source: HTTP is warned about, HTTPS is not', async ({ page }) => {
  await page.goto('/#/settings/sources/new')
  await page.getByRole('dialog').getByLabel('Protocol').selectOption('winrm')
  const warning = page.getByTestId('winrm-http-warning')
  await expect(page.getByLabel('Scheme')).toHaveValue('https')
  await expect(warning).toHaveCount(0)

  await page.getByLabel('Scheme').selectOption('http')
  await expect(warning).toBeVisible()
  await expect(warning).toContainText("doesn't use TLS")

  await page.getByLabel('Scheme').selectOption('https')
  await expect(warning).toHaveCount(0)
})

test('WinRM source: the editor says WinRM is deprecated and opens the migration guide in the help', async ({
  page,
}) => {
  await page.goto('/#/settings/sources/new')
  const editor = page.getByRole('dialog').filter({ has: page.getByLabel('Protocol') })
  const warning = page.getByTestId('winrm-deprecated-warning')
  await expect(warning).toHaveCount(0)

  await editor.getByLabel('Protocol').selectOption('winrm')
  await expect(warning).toBeVisible()
  await expect(warning).toContainText(
    'WinRM is deprecated and will be removed in a future major release.',
  )
  // No link out of the installation: a button that opens the in-app help.
  await expect(warning.getByRole('link')).toHaveCount(0)
  const howToMove = warning.getByRole('button', { name: 'How to move a WinRM source' })
  await howToMove.click()
  const panel = page.getByRole('dialog', { name: 'Moving a WinRM source' })
  await expect(panel).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(howToMove).toBeFocused()
  // The editor stays open behind it.
  await expect(editor.getByLabel('Protocol')).toHaveValue('winrm')

  await editor.getByLabel('Protocol').selectOption('agent')
  await expect(warning).toHaveCount(0)
})
