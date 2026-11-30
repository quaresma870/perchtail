import { get } from 'svelte/store'
import { currentUser } from './auth'
import { canManageSystemSettings } from './settings-nav'
import { loadSystemWarnings } from './system-settings-page'
import type { CurrentUser, SystemWarning } from './types'

// Where each setup warning (GET /system-settings/warnings) is shown, and
// what its button does. The server sends only the warnings that apply, and
// only to whoever manages system settings; nobody else asks for them.

/** The pages that show setup warnings: every page of system settings
 * (SystemSettingsPage.svelte), Sign-in security being one of them, and
 * Settings -> Sources, Users and Roles. */
export type WarningPage = 'system-settings' | 'sign-in-security' | 'sources' | 'users' | 'roles'

const SYSTEM_SETTINGS_PAGES: WarningPage[] = ['system-settings', 'sign-in-security']

/** The warnings that put the stored data at risk. */
export const CRITICAL_WARNINGS = new Set(['weak_credential_encryption_key', 'database_tls_not_verified'])

const PLACES: Record<string, WarningPage[]> = {
  weak_credential_encryption_key: [...SYSTEM_SETTINGS_PAGES, 'sources', 'users', 'roles'],
  database_tls_not_verified: [...SYSTEM_SETTINGS_PAGES, 'sources', 'users', 'roles'],
  mfa_local_accounts_off: ['sign-in-security'],
  winrm_deprecated: ['sources'],
}

/** Whether `warning` is shown on `page`. A code this version doesn't know is
 * shown on the system settings pages. */
export function showsOn(code: string, page: WarningPage): boolean {
  return (PLACES[code] ?? SYSTEM_SETTINGS_PAGES).includes(page)
}

/** The warnings of `warnings` that `page` shows, in the server's order. */
export function warningsFor(warnings: SystemWarning[], page: WarningPage): SystemWarning[] {
  return warnings.filter((warning) => showsOn(warning.code, page))
}

export const isCritical = (code: string): boolean => CRITICAL_WARNINGS.has(code)

/** The setting a warning's button goes to on the page that has it, instead
 * of opening the help: the id of its control, for whoever may change it
 * (`superAdminOnly`: anyone else gets the help, since a disabled control
 * can't take the focus). */
const SETTING_TARGETS: Partial<
  Record<string, { page: WarningPage; elementId: string; superAdminOnly: boolean }>
> = {
  mfa_local_accounts_off: {
    page: 'sign-in-security',
    elementId: 'setting-require-mfa-local-accounts',
    superAdminOnly: true,
  },
}

export type WarningAction =
  | { kind: 'setting'; label: string; elementId: string }
  | { kind: 'help'; label: string; help: string }
  | null

const HELP_LABELS: Record<string, string> = {
  weak_credential_encryption_key: 'How to rotate',
  database_tls_not_verified: 'How to fix',
  mfa_local_accounts_off: 'How to fix',
  winrm_deprecated: 'How to move',
}

/** What the warning's button does on `page` for `user`: go to the setting
 * it is about, open its help section, or nothing (no button). */
export function warningAction(
  warning: SystemWarning,
  page: WarningPage,
  user: CurrentUser | null,
): WarningAction {
  const target = SETTING_TARGETS[warning.code]
  if (target && target.page === page && (!target.superAdminOnly || user?.is_super_admin)) {
    return { kind: 'setting', label: 'Go to the setting', elementId: target.elementId }
  }
  if (!warning.help) return null
  return { kind: 'help', label: HELP_LABELS[warning.code] ?? 'How to fix', help: warning.help }
}

/** The warnings `page` shows, for whoever manages system settings; nothing,
 * and no request, for anyone else (the server would refuse them). */
export async function loadWarningsFor(page: WarningPage): Promise<SystemWarning[]> {
  if (!canManageSystemSettings(get(currentUser))) return []
  return warningsFor(await loadSystemWarnings(), page)
}
