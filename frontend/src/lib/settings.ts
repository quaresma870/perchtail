import { writable } from 'svelte/store'
import { api } from './api'
import type { SystemSettings } from './types'

// Readable by any authenticated user (see backend/app/api/system_settings.py)
// -- needed to decide whether to render the Audit log page at all, for
// everyone, not just whoever can change it. Defaults keep every feature on
// until the real value loads, so nothing flashes hidden then visible.
export const systemSettings = writable<SystemSettings>({
  audit_view_enabled: true,
  audit_retention_days: 365,
  audit_folder_listings: true,
  source_max_roots: 20,
  connections_view_switchable: true,
  connections_view_default: 'list',
  update_check_enabled: true,
  password_min_length: 12,
  password_max_length: 128,
  password_reject_simple: true,
  password_reject_personal: true,
  password_history: 0,
  password_required_classes: 0,
  password_max_age_days: 0,
  explorer_sort_default: 'name_asc',
  explorer_refresh_seconds: 30,
  tail_interval_seconds: 2,
  source_check_minutes: 10,
  name_index_enabled: true,
  name_index_minutes: 30,
  alerts_interval_seconds: 60,
  credential_max_age_days: 90,
  concurrency_global: 32,
  concurrency_per_source: 8,
  concurrency_user_transfers: 2,
  listing_max_entries: 5000,
  open_from_end_mb: 50,
  backup_interval_hours: 0,
  redaction_enabled: false,
  redaction_downloads: true,
  redaction_download_suffix: true,
  require_mfa_local_accounts: true,
  password_reset_enabled: false,
  password_reset_minutes: 30,
  password_context_words: [],
  session_idle_minutes: 60,
  session_lifetime_hours: 12,
  session_lifetime_source: 'environment',
  session_max_per_user: 0,
  session_limit_action: 'end_oldest',
  signin_banner_text: '',
  temporary_access_enabled: false,
  temporary_access_max_hours: 168,
  // Off until the real value says otherwise: the Alerts menu isn't shown
  // to then disappear.
  alerts_enabled: false,
  system_notifications_enabled: false,
  password_reset_unavailable: null,
  one_click_upgrade_enabled: false,
  one_click_upgrade_locked: false,
})

// Whether the settings above came from the server at least once, so a page
// that depends on one (the Alerts page) can wait instead of judging by the
// defaults.
export const systemSettingsLoaded = writable(false)

let loadedAt = 0

export async function refreshSystemSettings(): Promise<void> {
  try {
    const settings = await api.get<SystemSettings>('/system-settings')
    systemSettings.set(settings)
    systemSettingsLoaded.set(true)
    loadedAt = Date.now()
  } catch {
    // Non-fatal -- keep the optimistic default rather than blocking the app
    // on a settings fetch failing.
  }
}

// Settings an admin changes reach users who already have the app open on
// their next navigation or when they come back to the tab, instead of only
// after a reload. At most one request per `maxAgeMs`.
export function refreshSystemSettingsIfStale(maxAgeMs = 30_000): Promise<void> | undefined {
  if (Date.now() - loadedAt < maxAgeMs) return undefined
  loadedAt = Date.now()
  return refreshSystemSettings()
}
