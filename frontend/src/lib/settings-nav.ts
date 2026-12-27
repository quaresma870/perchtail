import type { SettingsIconName } from './settings-icon-paths'
import type { CurrentUser, GlobalCapability } from './types'

// The Settings sidebar: pages grouped in sections. Each page is shown only to
// whoever may use it; the server decides on every request anyway. A group
// with no page for the user isn't shown.

export interface SettingsPage {
  label: string
  path: string
  /** The icon shown before the page's name in the sidebar. */
  icon: SettingsIconName
  /** The in-app help section of the page (`<doc>` or `<doc>/<anchor>`), opened
   * by the Help button next to its title; none, no button. */
  help?: string
}

export interface SettingsGroup {
  label: string
  pages: SettingsPage[]
}

type Visibility = (user: CurrentUser, auditViewEnabled: boolean) => boolean

interface PageDefinition extends SettingsPage {
  visible: Visibility
}

const has =
  (capability: GlobalCapability): Visibility =>
  (user) =>
    user.is_super_admin || user.global_capabilities.includes(capability)
const everyone: Visibility = () => true
const superAdmin: Visibility = (user) => user.is_super_admin

/** Whoever may read the audit log, while the page is turned on. */
export function canViewAuditLog(user: CurrentUser | null, auditViewEnabled: boolean): boolean {
  return !!user && auditViewEnabled && has('view_audit_log')(user, auditViewEnabled)
}

/** Whoever manages system settings, who sets the audit log up on its page. */
export function canManageSystemSettings(user: CurrentUser | null): boolean {
  return !!user && has('manage_system_settings')(user, true)
}

/** The Audit log page: its viewer, its settings, or both. */
export function canOpenAuditLogPage(user: CurrentUser | null, auditViewEnabled: boolean): boolean {
  return canViewAuditLog(user, auditViewEnabled) || canManageSystemSettings(user)
}

/** Whether the Alerts page can be used, or why not: alerts turned off
 * deployment-wide (`alerts_enabled`), or a user who isn't a super admin and
 * doesn't hold `manage_alerts`, the capability the server asks for to
 * create, change and test alerts. */
export type AlertsAccess = 'allowed' | 'turned_off' | 'not_allowed'

export const ALERTS_TURNED_OFF = 'Alerts are turned off.'
export const ALERTS_NOT_ALLOWED = "You can't use alerts."

export function alertsAccess(user: CurrentUser | null, alertsEnabled: boolean): AlertsAccess {
  if (!user) return 'not_allowed'
  if (!alertsEnabled) return 'turned_off'
  return has('manage_alerts')(user, true) ? 'allowed' : 'not_allowed'
}

/** The Alerts link in the top menu. */
export function showsAlertsMenu(user: CurrentUser | null, alertsEnabled: boolean): boolean {
  return alertsAccess(user, alertsEnabled) === 'allowed'
}

// Each page's help section id (`<doc>` or `<doc>/<anchor>`) is written as a
// plain single-quoted string right after "help: ", on a line of its own:
// backend/tests/test_help_links.py finds them with a regex and checks that
// every one exists in the help index for a super admin.
const GROUPS: { label: string; pages: PageDefinition[] }[] = [
  {
    label: 'Sources',
    pages: [
      {
        label: 'Sources',
        path: '/settings/sources',
        icon: 'server',
        help: 'admin-guide/sources',
        visible: everyone,
      },
      {
        label: 'Folders',
        path: '/settings/folders',
        icon: 'folders',
        help: 'admin-guide/customers-and-folders',
        visible: has('create_source'),
      },
      {
        label: 'Agents',
        path: '/settings/agents',
        icon: 'plug-connected',
        help: 'admin-guide/agents',
        visible: has('create_source'),
      },
      {
        label: 'Source defaults',
        path: '/settings/source-defaults',
        icon: 'adjustments',
        help: 'configuration/settings--source-defaults',
        visible: has('manage_system_settings'),
      },
    ],
  },
  {
    label: 'Access',
    pages: [
      {
        label: 'Users',
        path: '/settings/users',
        icon: 'users',
        help: 'admin-guide/users',
        visible: has('manage_users'),
      },
      {
        label: 'Roles',
        path: '/settings/roles',
        icon: 'shield-lock',
        help: 'admin-guide/roles-and-capabilities',
        visible: has('manage_roles'),
      },
      {
        label: 'Groups',
        path: '/settings/groups',
        icon: 'users-group',
        help: 'admin-guide/groups-and-a-users-own-grants',
        visible: has('manage_roles'),
      },
      {
        label: 'Temporary access',
        path: '/settings/temporary-access',
        icon: 'clock',
        help: 'admin-guide/temporary-access',
        visible: has('manage_users'),
      },
      {
        label: 'Single sign-on',
        path: '/settings/sso',
        icon: 'key',
        help: 'admin-guide/single-sign-on',
        visible: has('manage_sso'),
      },
      {
        label: 'Sign-in security',
        path: '/settings/sign-in-security',
        icon: 'lock',
        help: 'configuration/settings--sign-in-security',
        visible: has('manage_system_settings'),
      },
    ],
  },
  {
    label: 'Content',
    pages: [
      {
        label: 'Redaction',
        path: '/settings/redaction',
        icon: 'eye-off',
        help: 'admin-guide/redaction',
        visible: superAdmin,
      },
      {
        label: 'Severity indicators',
        path: '/settings/severity-indicators',
        icon: 'alert-triangle',
        help: 'admin-guide/severity-indicators',
        visible: has('manage_system_settings'),
      },
      {
        label: 'Explorer and limits',
        path: '/settings/explorer',
        icon: 'gauge',
        help: 'configuration/settings--explorer-and-limits',
        visible: has('manage_system_settings'),
      },
    ],
  },
  {
    label: 'Operations',
    pages: [
      {
        label: 'Alerts',
        path: '/settings/alerts',
        icon: 'bell',
        help: 'configuration/settings--alerts',
        visible: has('manage_system_settings'),
      },
      {
        label: 'Notifications',
        path: '/settings/notifications',
        icon: 'bell',
        help: 'admin-guide/notification-channels',
        visible: has('manage_alerts'),
      },
      {
        label: 'Email',
        path: '/settings/email',
        icon: 'mail',
        help: 'admin-guide/email',
        visible: superAdmin,
      },
      {
        label: 'Backups and updates',
        path: '/settings/backups',
        icon: 'database-export',
        help: 'configuration/settings--backups-and-updates',
        visible: has('manage_system_settings'),
      },
      {
        label: 'Monitoring',
        path: '/settings/monitoring',
        icon: 'activity',
        help: 'configuration/settings--monitoring',
        visible: has('manage_system_settings'),
      },
      {
        label: 'Import / export',
        path: '/settings/import-export',
        icon: 'transfer',
        help: 'bulk-import',
        visible: superAdmin,
      },
    ],
  },
  {
    label: 'Audit',
    pages: [
      {
        label: 'Audit log',
        path: '/settings/audit-log',
        icon: 'list-search',
        help: 'admin-guide/audit-log',
        visible: (user, enabled) => canOpenAuditLogPage(user, enabled),
      },
      {
        label: 'Access review',
        path: '/settings/access-review',
        icon: 'user-check',
        help: 'admin-guide/access-review',
        visible: has('view_access_report'),
      },
    ],
  },
]

/** The sidebar's groups and pages for this user, in order, empty groups left out. */
export function settingsNavGroups(
  user: CurrentUser | null,
  auditViewEnabled: boolean,
): SettingsGroup[] {
  if (!user) return []
  return GROUPS.map((group) => ({
    label: group.label,
    pages: group.pages
      .filter((page) => page.visible(user, auditViewEnabled))
      .map(({ label, path, icon, help }) => ({ label, path, icon, help })),
  })).filter((group) => group.pages.length > 0)
}

/** Whether `hash` (without the leading "#") is `path` or a page below it. */
export function isSettingsPageActive(hash: string, path: string): boolean {
  return hash === path || hash.startsWith(path + '/')
}

/** The help section of the Settings page `hash` is on (or below), if it has
 * one. Visibility is the help index's business, not the sidebar's. */
export function settingsPageHelp(hash: string): string | undefined {
  for (const group of GROUPS) {
    for (const page of group.pages) {
      if (isSettingsPageActive(hash, page.path)) return page.help
    }
  }
  return undefined
}
