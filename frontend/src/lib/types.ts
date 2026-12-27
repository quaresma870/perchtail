export type Protocol = 'ssh' | 'smb' | 'winrm' | 'local' | 'agent'
export type RuleType = 'include' | 'exclude'
export type PatternKind = 'glob' | 'regex'
export type ScopeType = 'customer' | 'folder' | 'source'
export type SeverityLevel = 'error' | 'warning' | 'info' | 'debug'
export type Capability = 'view' | 'download' | 'manage_rules' | 'manage_source' | 'run_now'
export type GlobalCapability =
  | 'manage_users'
  | 'manage_roles'
  | 'manage_sso'
  | 'create_source'
  | 'manage_system_settings'
  | 'view_audit_log'
  | 'manage_alerts'
  | 'view_access_report'

export interface CurrentUser {
  id: number
  username: string
  // My profile; read-only for SSO accounts (auth_provider not 'local').
  display_name: string | null
  email: string | null
  auth_provider: 'local' | 'oidc' | 'saml'
  // The display choices this user made; missing keys follow the
  // System defaults.
  preferences: Partial<Record<'explorer_sort' | 'connections_view' | 'notification_emails', string>>
  role_id: number
  active: boolean
  must_change_password: boolean
  mfa_enabled: boolean
  // This account must use MFA (super admin, any global capability, or the
  // "Require MFA for local accounts" setting): without it, it can only set
  // it up.
  mfa_required: boolean
  is_super_admin: boolean
  global_capabilities: GlobalCapability[]
}

export interface Customer {
  id: number
  name: string
}

export interface Folder {
  id: number
  name: string
  customer_id: number
  parent_folder_id: number | null
}

export interface FolderPathEntry {
  id: number
  name: string
}

export interface Source {
  id: number
  name: string
  customer_id: number | null
  customer_name: string | null
  folder_id: number | null
  folder_name: string | null
  // Full ancestor chain, root-to-leaf, excluding the customer itself --
  // lets the Viewer's connections-home tree reconstruct the whole nested
  // customer/folder hierarchy client-side without a separate (admin-gated)
  // /folders call. Empty when the source sits directly under its customer.
  folder_path: FolderPathEntry[]
  protocol: Protocol
  host: string
  port: number | null
  base_path: string
  // Two or more folders read by this source, shown as top-level
  // folders named by label; empty for an ordinary single-folder source.
  roots: SourceRoot[]
  // WinRM: the stored scheme (null = still inferred from the port)
  // and the one in effect; a CA certificate trusted for its HTTPS listener.
  winrm_scheme: 'https' | 'http' | null
  // JEA endpoint, or null for the WinRS shell.
  winrm_configuration: string | null
  winrm_effective_scheme: 'https' | 'http' | null
  tls_ca_pem: string | null
  // SMB: require signed messages; ask for SMB 3 encryption.
  smb_require_signing: boolean
  smb_encrypt: boolean
  enabled: boolean
  is_system: boolean
  rule_count: number
  has_credential: boolean
  // When the credential was last set; null if unknown or none.
  credential_updated_at: string | null
  has_agent_token: boolean
  agent_connected: boolean
  agent_last_seen_at: string | null
  agent_os: string | null
  // The version the agent reported, and whether it's older than the server.
  agent_version: string | null
  agent_outdated: boolean
  // What the agent last announced it can do: "redaction/1"
  // when it redacts on its own host.
  agent_features: string[]
  // Reachability: last known, shared by every user; for an agent
  // source, its live connection.
  status: 'ok' | 'failing' | 'unknown'
  status_checked_at: string | null
  status_message: string | null
  // File-name index: on/off, when it last listed the source, how many
  // files it found, and why the last pass stopped short (null: it didn't).
  name_index_enabled: boolean
  name_indexed_at: string | null
  name_index_files: number | null
  name_index_message: string | null
  // Agent sources: the agent's connection was taken over by one from another
  // address (two agents may share the token), until a connection takes over
  // none. Only sent to users with manage_source; absent from older servers.
  agent_connection_replaced?: AgentConnectionReplaced | null
  // What the current user may do on this source; the backend still
  // enforces every action on its own.
  my_capabilities: Capability[]
}

export interface AgentConnectionReplaced {
  previous_address: string | null
  address: string | null
  at: string
}

export interface SourceRoot {
  label: string
  path: string
}

export interface FolderPickEntry {
  name: string
  path: string
}

export interface FolderPickResult {
  protocol: Protocol
  path: string
  parent: string | null
  kind: 'folders' | 'shares' | 'drives'
  entries: FolderPickEntry[]
  truncated: boolean
}

export interface Rule {
  id: number
  order: number
  type: RuleType
  pattern: string
  pattern_kind: PatternKind
  notes: string | null
}

export interface SeverityPattern {
  id: number
  source_id: number | null
  level: SeverityLevel
  pattern: string
  pattern_kind: PatternKind
  enabled: boolean
  highlight_line: boolean
  include_in_navigation: boolean
}

// A redaction rule, system-wide (source_id null) or a source's
// own: a built-in detector (detector set, no pattern) or a custom RE2
// pattern. Super admins only.
export interface RedactionRule {
  id: number
  source_id: number | null
  name: string
  detector: string | null
  pattern: string | null
  secret_group: number | null
  max_length: number | null
  enabled: boolean
  order: number
  notes: string | null
}

// What a custom pattern replaces in text the admin typed
// (POST /redaction-rules/test): character offsets in the sample.
export interface RedactionTestResult {
  redacted: string
  matches: { start: number; end: number }[]
}

export interface Role {
  id: number
  name: string
  is_builtin: boolean
  is_super_admin: boolean
  global_capabilities: GlobalCapability[]
}

export interface RoleGrant {
  id: number
  role_id: number
  scope_type: ScopeType
  scope_id: number
  capabilities: Capability[]
}

/** A grant on a customer, folder or source, of a role, a group or one user
 * (their own grants). */
export interface ScopedGrant {
  id: number
  scope_type: ScopeType
  scope_id: number
  capabilities: Capability[]
}

// User groups: GET /groups. Managed with manage_roles; members with
// manage_users.
export interface UserGroup {
  id: number
  name: string
  description: string | null
  // The identity provider group whose SSO sign-ins fill this group, or null.
  idp_group: string | null
  created_at: string
  member_count: number
  grant_count: number
}

export interface GroupGrant extends ScopedGrant {
  group_id: number
}

export interface UserGrant extends ScopedGrant {
  user_id: number
}

export interface GroupMember {
  id: number
  username: string
  display_name: string | null
  active: boolean
  // `idp`: added by an SSO sign-in, which alone removes it (or
  // remove-sso-members); `manual`: added by an admin.
  source: 'manual' | 'idp'
}

// Temporary access: GET /temporary-access, the grants that haven't
// expired. Times are UTC without a zone, like every other time in the API.
export interface TemporaryAccess {
  id: number
  user_id: number | null
  group_id: number | null
  holder_name: string | null
  scope_type: ScopeType
  scope_id: number
  scope_name: string | null
  capabilities: Capability[]
  expires_at: string
  reason: string
  created_by_id: number | null
  created_by_name: string | null
  created_at: string
}

// GET /auth/me/access: My profile's groups and temporary access.
export interface MyTemporaryAccess {
  id: number
  group_id: number | null
  group_name: string | null
  scope_type: ScopeType
  scope_id: number
  scope_name: string | null
  capabilities: Capability[]
  expires_at: string
  reason: string
}

export interface MyAccess {
  groups: { id: number; name: string; description: string | null }[]
  temporary_access: MyTemporaryAccess[]
}

// GET /users/{id}/access/sources/{source_id}: "Why can this user see…?".
export interface SourceAccessExplanation {
  generated_at: string
  user: { id: number; username: string; display_name: string | null }
  source: AccessReportPlace
  capabilities: { capability: Capability; via: AccessReportVia[] }[]
  via: AccessReportVia[]
}

export interface AppUser {
  id: number
  username: string
  display_name: string | null
  email: string | null
  role_id: number
  active: boolean
  must_change_password: boolean
  auth_provider: 'local' | 'oidc' | 'saml'
  last_login_at: string | null
}

// The access report (backend/app/access_report.py).
export type AccessReportView = 'users' | 'sources'
export type AccessReportFlag =
  | 'super_admin'
  | 'global_capabilities'
  | 'local_without_mfa'
  | 'must_change_password'
  | 'inactive'
  | 'reaches_all_sources'
  | 'temporary_access'

/** Who gives an access: a role, a group, the user's own grants or one
 * temporary grant. */
export type AccessReportPrincipalType = 'role' | 'group' | 'user' | 'temporary'

/** What decided one access. A scope above the generator's own has no id
 * or name and `above_your_scope` set. `principal_name` is the role's or
 * group's name, the username for own grants, and for a temporary grant the
 * user or group it was given to (`holder_type`), with its end and reason.
 * A group or role beyond the viewer's authority has no id or name (both
 * null). */
export interface AccessReportVia {
  principal_type: AccessReportPrincipalType
  principal_id: number | null
  principal_name: string | null
  scope_type: ScopeType | 'super_admin'
  scope_id: number | null
  scope_name: string | null
  above_your_scope: boolean
  /** What this principal gives on the source. */
  capabilities: Capability[]
  holder_type: 'user' | 'group' | null
  expires_at: string | null
  reason: string | null
}

/** A source and where it sits, cut at the generator's boundary. */
export interface AccessReportPlace {
  source_id: number
  source_name: string
  is_system: boolean
  customer_id: number | null
  customer_name: string | null
  folder_path: string[]
  folder_path_truncated: boolean
}

export interface AccessReportAccess extends AccessReportPlace {
  capabilities: Capability[]
  via: AccessReportVia[]
}

export interface AccessReportRoleRef {
  id: number
  name: string
}

/** A user's role in the access report. One beyond a delegated viewer's
 * authority has no id or name (both null) and `outside_authority` set. */
export interface AccessReportRole {
  id: number | null
  name: string | null
  outside_authority?: boolean
}

export interface AccessReportUser {
  id: number
  username: string
  display_name: string | null
  role: AccessReportRole
  groups: AccessReportRoleRef[]
  auth_provider: 'local' | 'oidc' | 'saml'
  sso_role_group: string | null
  last_login_at: string | null
  mfa: 'enabled' | 'disabled' | 'idp'
  global_capabilities: GlobalCapability[]
  flags: AccessReportFlag[]
  reaches_all_sources: { capabilities: Capability[]; customer_grant_on_every_customer: boolean }
  access: AccessReportAccess[]
}

export interface AccessReportHolder {
  id: number
  username: string
  display_name: string | null
  role: AccessReportRole
  capabilities: Capability[]
  via: AccessReportVia[]
}

export interface AccessReportSource extends AccessReportPlace {
  users: AccessReportHolder[]
}

export interface AccessReportHeader {
  generated_at: string
  generated_by: { id: number; username: string }
  scope: 'full' | 'delegated'
  view: AccessReportView
  parameters: { inactive_days: number }
}

export interface AccessReportByUser extends AccessReportHeader {
  users: AccessReportUser[]
}

export interface AccessReportBySource extends AccessReportHeader {
  sources: AccessReportSource[]
}

export interface BrowseEntry {
  name: string
  path: string
  is_dir: boolean
  size: number
  is_archive: boolean
  // Last modification, seconds since the epoch; null when the
  // source doesn't say (push agents older than 0.6).
  mtime?: number | null
}

export interface ConnectionCheckResult {
  ok: boolean
  detail: string
}

export interface AgentTokenResult {
  token: string
}

export interface SSOProvider {
  id: number
  protocol: 'oidc'
  name: string
  enabled: boolean
  issuer: string
  client_id: string
  scopes: string
  group_claim: string | null
  // The saved settings can't be decrypted with the current key: issuer,
  // client ID and scopes come back empty and the secret must be re-entered.
  secret_unreadable: boolean
}

// Settings -> Email (GET/PUT /smtp-settings, super admins only). The
// password is never returned: password_set says whether one is saved.
export interface SmtpSettings {
  host: string
  port: number
  security: 'starttls' | 'tls'
  username: string | null
  password_set: boolean
  from_address: string
  from_name: string | null
  tls_ca_pem: string | null
  enabled: boolean
  updated_at: string
}

export interface SSOStatus {
  enabled: boolean
  name: string | null
}

// GET /auth/login-options: what the login page offers besides signing in.
export interface LoginOptions {
  password_reset: boolean
  // The sign-in banner, shown as plain text above the form; null when none.
  signin_banner: string | null
}

// POST /auth/password-reset/check.
export interface PasswordResetCheck {
  valid: boolean
  policy: PasswordPolicy | null
}

export interface GroupRoleMapping {
  id: number
  order: number
  group_name: string
  role_id: number
  // Null, with role_outside_authority, for a delegated admin when the role
  // is beyond their own authority: they don't see its name.
  role_name: string | null
  role_outside_authority: boolean
}

// What a sign-in does once its user has the most sessions allowed.
export type SessionLimitAction = 'end_oldest' | 'refuse'

export interface SystemSettings {
  audit_view_enabled: boolean
  audit_retention_days: number
  // Whether listing a folder below a source's root is audited.
  audit_folder_listings: boolean
  // Folders one source may read: 1 = feature off, 100 at most.
  source_max_roots: number
  connections_view_switchable: boolean
  connections_view_default: 'list' | 'tree'
  // The daily release check; UPDATE_CHECK=false overrides it.
  update_check_enabled: boolean
  // Password policy.
  password_min_length: number
  password_max_length: number
  password_reject_simple: boolean
  password_reject_personal: boolean
  password_history: number
  password_required_classes: number
  password_max_age_days: number
  // Explorer.
  explorer_sort_default: ExplorerSort
  explorer_refresh_seconds: number
  tail_interval_seconds: number
  // Background source check, minutes; 0 = off.
  source_check_minutes: number
  // File-name index.
  name_index_enabled: boolean
  name_index_minutes: number
  // Live alerts: seconds between checks, 15..3600.
  alerts_interval_seconds: number
  // Warn about credentials older than this, days; 0 = off.
  credential_max_age_days: number
  // Server-side limits: listings, opens, downloads and folder ZIPs
  // at once in all and per source; downloads and ZIPs per user.
  concurrency_global: number
  concurrency_per_source: number
  concurrency_user_transfers: number
  // Most entries a folder or archive listing returns.
  listing_max_entries: number
  open_from_end_mb: number
  // Scheduled backup, hours between backups, 1..168; 0 = off.
  backup_interval_hours: number
  // Redaction, changed by super admins only: on, whether
  // downloads are redacted too, and whether their name says so.
  redaction_enabled: boolean
  redaction_downloads: boolean
  redaction_download_suffix: boolean
  // MFA for every local account, not only administrators; super admins only.
  require_mfa_local_accounts: boolean
  // Password recovery by email: super admins only.
  password_reset_enabled: boolean
  password_reset_minutes: number
  password_context_words: string[]
  session_idle_minutes: number
  // How long a session lasts from its sign-in, in hours (1..720), and
  // whether that is SESSION_TTL_HOURS (nothing saved yet) or the saved value.
  session_lifetime_hours: number
  session_lifetime_source: 'environment' | 'setting'
  // The most sessions one user may have (0 = no limit, up to 100), and what
  // a sign-in past it does.
  session_max_per_user: number
  session_limit_action: SessionLimitAction
  // Shown on the sign-in page as plain text; empty = no banner. Super admins
  // change it.
  signin_banner_text: string
  // Temporary access: whether it can be given (super admins change
  // it), and the longest an admin may give, in hours (1..2160).
  temporary_access_enabled: boolean
  temporary_access_max_hours: number
  // Live alerts as a whole (super admins change it). Off, existing alerts
  // are paused and can only be listed and deleted.
  alerts_enabled: boolean
  // PerchTail's own events told to system channels (super admins change
  // it); independent of alerts_enabled.
  system_notifications_enabled: boolean
  // Why it can't be turned on or doesn't work now, or null when it can.
  password_reset_unavailable: string | null
  // The one-click server upgrade: changed by super admins only, and locked
  // off while ONE_CLICK_UPGRADE=off on the server.
  one_click_upgrade_enabled: boolean
  one_click_upgrade_locked: boolean
}

// A problem with how the instance is set up that only its operator can fix
// (GET /system-settings/warnings), such as a weak CREDENTIAL_ENCRYPTION_KEY.
export interface SystemWarning {
  code: string
  message: string
  advice: string
  // The help section that explains the fix (lib/help.ts), or null.
  help: string | null
}

// GET /system-settings/backups: the backups in BACKUP_DIR, newest
// first. Listed only, never downloadable.
export interface BackupInfo {
  name: string
  created_at: string
  size_bytes: number
  reason: 'manual' | 'scheduled' | 'pre-upgrade'
}

export type ExplorerSort = 'name_asc' | 'name_desc' | 'mtime_desc' | 'mtime_asc' | 'size_desc'

// GET /auth/password-policy: the rules a new password must follow.
export interface PasswordPolicy {
  min_length: number
  max_length: number
  reject_simple: boolean
  reject_personal: boolean
  history: number
  required_classes: number
  max_age_days: number
}

// How this instance was installed, from PERCHTAIL_INSTALL: the Docker image
// sets docker, the Helm chart kubernetes; anything else is source.
export type InstallMethod = 'docker' | 'kubernetes' | 'source'

// Settings -> Backups and updates -> Updates, super admins only.
export interface UpdateStatus {
  enabled: boolean
  disabled_by_env: boolean
  running_version: string
  install_method: InstallMethod
  latest_version: string | null
  latest_name: string | null
  latest_url: string | null
  latest_published_at: string | null
  latest_digest: string | null
  latest_verified_with: 'primary' | 'reserve' | null
  update_available: boolean
  last_checked_at: string | null
  last_success_at: string | null
  last_error: string | null
}

export interface AuditLogEntry {
  id: number
  user_id: number | null
  username: string | null
  action: string
  target_type: string | null
  target_id: number | null
  // UTC, ending in Z.
  timestamp: string
  metadata: Record<string, unknown> | null
  // Where it came from; null for background jobs and entries before 0.7.0.
  client_ip: string | null
  user_agent: string | null
  session_id: string | null
  // The target by name, as recorded, or its current name for entries
  // older than 0.5.3 (target_name_is_current).
  target_name: string | null
  target_context: string | null
  target_name_is_current: boolean
  target_exists: boolean
}

export interface AuditLogPage {
  items: AuditLogEntry[]
  total: number
}

export interface AuditLogFilterOptions {
  actions: string[]
  target_types: string[]
  /** Per named target type, the targets in the log (newest first). */
  targets: Record<string, { id: number; name: string }[]>
}

export interface AuditIntegrityStatus {
  // 'race_breaks': the only breaks match the race of concurrent writes before 0.5.2 and a super admin can
  // record them as known.
  status: 'unknown' | 'ok' | 'broken' | 'race_breaks'
  last_checked_at: string | null
  broken_row_id: number | null
  race_break_count: number
  known_break_count: number
  known_breaks_recorded_at: string | null
}

export interface AuthSessionInfo {
  id: number
  created_at: string
  last_seen_at: string | null
  expires_at: string
  user_agent: string | null
  is_current: boolean
}

export interface MfaEnrollResponse {
  secret: string
  otpauth_uri: string
}

export interface MfaBackupCodesResponse {
  backup_codes: string[]
}

// Live alerts: at most one of source_id/folder_id/customer_id is set;
// none means every source the owner can view.
export interface Alert {
  id: number
  name: string
  query: string
  regex: boolean
  source_id: number | null
  folder_id: number | null
  customer_id: number | null
  file_glob: string
  // Where its matches go (Settings -> Notifications).
  channels: AlertChannel[]
  enabled: boolean
  last_checked_at: string | null
  last_fired_at: string | null
  failed_deliveries: number
  last_error: string | null
}

export interface AlertChannel {
  id: number
  name: string
  kind: string
  enabled: boolean
  // A webhook's URL is never sent back: only its scheme, host and port
  // (`https://hooks.example.com/…`). None for an email channel.
  url_masked: string | null
  // The URL is plain http:// (saved before https:// was required).
  insecure: boolean
}

export interface NotificationRecipient {
  id: number
  username: string
  display_name: string | null
}

export interface NotificationChannel extends AlertChannel {
  // An email channel's recipients.
  recipients: NotificationRecipient[]
  // A system email channel's addresses: how many, each masked.
  address_count: number
  addresses_masked: string[]
  user_id: number
  owner: string | null
  system: boolean
  include_names: boolean
  include_lines: boolean
  alert_ids: number[]
  last_delivered_at: string | null
  last_error: string | null
  failed_deliveries: number
}

// PerchTail's own events (GET /notifications/system-events), super admins only.
export type SystemEventName =
  | 'source.unreachable'
  | 'agent.disconnected'
  | 'backup.failed'
  | 'audit.chain_broken'
  | 'update.available'
  | 'security.weak_key'

export interface SystemEventState {
  event: SystemEventName
  // How many subjects (sources, or the installation) have it open, and
  // since when the earliest.
  open_count: number
  open_since: string | null
}

export interface ChannelSubscriptions {
  channel_id: number
  events: SystemEventName[]
}

export interface AlertCreate {
  name: string
  query: string
  regex?: boolean
  source_id?: number | null
  folder_id?: number | null
  customer_id?: number | null
  file_glob?: string
  // The channels to notify; or a webhook URL, which makes a channel of its own.
  channel_ids?: number[]
  webhook_url?: string
  enabled?: boolean
}

// Sending any of the scope fields replaces the whole scope.
export type AlertUpdate = Partial<AlertCreate>

export interface AlertTestResult {
  ok: boolean
  error: string | null
}

// What Settings -> Notifications warns about (GET /notifications/setup).
export interface NotificationSetup {
  // The system SMTP server is set up and on.
  email_configured: boolean
  // Messages link to PerchTail (PUBLIC_BASE_URL isn't its default).
  links: boolean
}

export interface ChannelTestResult {
  ok: boolean
  error: string | null
  recipients: { user_id: number | null; ok: boolean; error: string | null }[]
}

export interface MonitoringTokenResult {
  token: string
}

export interface MonitoringTokenStatus {
  configured: boolean
}

// Push-agent upgrades from the portal, Settings -> Agents.
export type AgentUpgradeSystemPolicy = 'off' | 'manual' | 'automatic'
export type AgentUpgradePolicy = 'inherit' | AgentUpgradeSystemPolicy

export type AgentUpgradeStatus =
  | 'requested'
  | 'accepted'
  | 'downloading'
  | 'installing'
  | 'restarting'
  | 'succeeded'
  | 'failed'
  | 'refused'
  | 'too_old'
  | 'timeout'

// One upgrade attempt.
export interface AgentUpgradeRun {
  id: number
  status: AgentUpgradeStatus
  message: string | null
  from_version: string | null
  to_version: string
  trigger: 'manual' | 'automatic'
  // Who asked; null when the schedule did.
  requested_by: string | null
  started_at: string
  finished_at: string | null
  // This failure reached the failure limit and suspended automatic upgrades.
  suspended_source: boolean
}

export interface AgentUpgradeWindowSummary {
  start: string
  end: string
  upgraded: number
  failed: number
  suspended: number
  running: number
}

// GET /agent-upgrades: the settings, the window, and what the server offers.
export interface AgentUpgradeOverview {
  policy: AgentUpgradeSystemPolicy
  // 0 = Monday.
  window_days: number[]
  window_start: string
  window_hours: number
  failure_limit: number
  concurrency: number
  // The server's time zone, which the window is in.
  timezone: string
  window_open: boolean
  next_window_start: string | null
  last_window: AgentUpgradeWindowSummary | null
  version: string
  bundled: boolean
  bundled_reason: string | null
}

// GET /agent-upgrades/agents: one row per push-agent source.
export interface AgentRow {
  source_id: number
  name: string
  customer: string | null
  enabled: boolean
  connected: boolean
  agent_version: string | null
  outdated: boolean
  // It last connected without saying where links lead: its files can't be
  // read until it's updated.
  update_required: boolean
  policy: AgentUpgradePolicy
  effective_policy: AgentUpgradeSystemPolicy
  failures: number
  suspended: boolean
  // Why Upgrade can't start now, or null.
  blocker: string | null
  last_run: AgentUpgradeRun | null
  upgrading: boolean
}

export interface AgentUpgradeHistory {
  total: number
  items: AgentUpgradeRun[]
}

export type AgentUpgradeResult = 'accepted' | 'refused' | 'too_old' | 'failed' | 'busy'

export interface AgentUpgradeStarted {
  result: AgentUpgradeResult
  detail: string | null
  run: AgentUpgradeRun | null
}

export interface BulkAgentUpgradeResult {
  source_id: number
  name: string | null
  result: AgentUpgradeResult | 'skipped'
  detail: string | null
}
