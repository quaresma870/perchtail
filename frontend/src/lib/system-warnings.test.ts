import { afterEach, describe, expect, it, vi } from 'vitest'
import type { CurrentUser, SystemWarning } from './types'

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return { ...actual, api: { get: vi.fn() } }
})

import { api } from './api'
import { currentUser } from './auth'
import {
  isCritical,
  loadWarningsFor,
  showsOn,
  warningAction,
  warningsFor,
  type WarningPage,
} from './system-warnings'

const get_ = api.get as unknown as ReturnType<typeof vi.fn>

const warning = (code: string, help: string | null = `doc/${code}`): SystemWarning => ({
  code,
  message: code,
  advice: '',
  help,
})

const ALL = [
  warning('weak_credential_encryption_key'),
  warning('database_tls_not_verified'),
  warning('mfa_local_accounts_off'),
  warning('winrm_deprecated'),
]

const codesOn = (page: WarningPage) => warningsFor(ALL, page).map((w) => w.code)

function user(overrides: Partial<CurrentUser>): CurrentUser {
  return {
    id: 1,
    username: 'u',
    display_name: null,
    email: null,
    auth_provider: 'local',
    preferences: {},
    role_id: 2,
    active: true,
    must_change_password: false,
    mfa_enabled: false,
    mfa_required: false,
    is_super_admin: false,
    global_capabilities: [],
    ...overrides,
  }
}

afterEach(() => {
  get_.mockReset()
  currentUser.set(null)
})

describe('where each warning shows', () => {
  it('shows the critical ones on every system settings page and on Sources, Users and Roles', () => {
    const critical = ['weak_credential_encryption_key', 'database_tls_not_verified']
    expect(codesOn('system-settings')).toEqual(critical)
    expect(codesOn('users')).toEqual(critical)
    expect(codesOn('roles')).toEqual(critical)
  })

  it('shows the MFA warning on Sign-in security only', () => {
    expect(codesOn('sign-in-security')).toEqual([
      'weak_credential_encryption_key',
      'database_tls_not_verified',
      'mfa_local_accounts_off',
    ])
    for (const page of ['system-settings', 'sources', 'users', 'roles'] as WarningPage[]) {
      expect(showsOn('mfa_local_accounts_off', page)).toBe(false)
    }
  })

  it('shows the WinRM warning on Sources only', () => {
    expect(codesOn('sources')).toEqual([
      'weak_credential_encryption_key',
      'database_tls_not_verified',
      'winrm_deprecated',
    ])
    for (const page of ['system-settings', 'sign-in-security', 'users', 'roles'] as WarningPage[]) {
      expect(showsOn('winrm_deprecated', page)).toBe(false)
    }
  })

  it('shows a warning it does not know on the system settings pages', () => {
    expect(showsOn('something_new', 'system-settings')).toBe(true)
    expect(showsOn('something_new', 'sign-in-security')).toBe(true)
    expect(showsOn('something_new', 'sources')).toBe(false)
  })

  it('calls the key and the database TLS critical', () => {
    expect(isCritical('weak_credential_encryption_key')).toBe(true)
    expect(isCritical('database_tls_not_verified')).toBe(true)
    expect(isCritical('mfa_local_accounts_off')).toBe(false)
    expect(isCritical('winrm_deprecated')).toBe(false)
  })
})

describe('the button of each warning', () => {
  const admin = user({ global_capabilities: ['manage_system_settings'] })
  const superAdmin = user({ is_super_admin: true })

  it('opens its help section with the label of its code', () => {
    expect(warningAction(ALL[0], 'sources', admin)).toEqual({
      kind: 'help',
      label: 'How to rotate',
      help: 'doc/weak_credential_encryption_key',
    })
    expect(warningAction(ALL[1], 'users', admin)).toMatchObject({ kind: 'help', label: 'How to fix' })
    expect(warningAction(ALL[3], 'sources', admin)).toMatchObject({ kind: 'help', label: 'How to move' })
  })

  it('goes to the MFA switch on Sign-in security for a super admin, instead of opening the help', () => {
    expect(warningAction(ALL[2], 'sign-in-security', superAdmin)).toEqual({
      kind: 'setting',
      label: 'Go to the setting',
      elementId: 'setting-require-mfa-local-accounts',
    })
    expect(warningAction(ALL[2], 'system-settings', superAdmin)).toMatchObject({
      kind: 'help',
      label: 'How to fix',
    })
  })

  it("opens the help of the MFA warning for an admin who can't change the switch", () => {
    const mfa = warning('mfa_local_accounts_off', 'configuration/settings--sign-in-security')
    expect(warningAction(mfa, 'sign-in-security', admin)).toEqual({
      kind: 'help',
      label: 'How to fix',
      help: 'configuration/settings--sign-in-security',
    })
    expect(warningAction(mfa, 'sign-in-security', null)).toMatchObject({ kind: 'help' })
  })

  it('has no button without a help section', () => {
    expect(warningAction(warning('winrm_deprecated', null), 'sources', admin)).toBeNull()
  })
})

describe('loading', () => {
  it('asks nobody without manage_system_settings', async () => {
    currentUser.set(user({ global_capabilities: ['manage_users'] }))
    expect(await loadWarningsFor('users')).toEqual([])
    expect(get_).not.toHaveBeenCalled()
  })

  it("filters the server's warnings for the page", async () => {
    currentUser.set(user({ global_capabilities: ['manage_system_settings'] }))
    get_.mockResolvedValueOnce(ALL)
    const shown = await loadWarningsFor('roles')
    expect(get_).toHaveBeenCalledWith('/system-settings/warnings')
    expect(shown.map((w) => w.code)).toEqual(['weak_credential_encryption_key', 'database_tls_not_verified'])
  })

  it('shows nothing when the server refuses', async () => {
    currentUser.set(user({ is_super_admin: true }))
    get_.mockRejectedValueOnce(new Error('403'))
    expect(await loadWarningsFor('sources')).toEqual([])
  })
})
