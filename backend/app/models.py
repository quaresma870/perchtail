from datetime import datetime
from enum import StrEnum
from typing import Optional

from sqlalchemy import JSON, BigInteger, Column, Enum, Integer, String
from sqlmodel import Field, Relationship, SQLModel, UniqueConstraint

# Enum columns are VARCHAR on every engine (native_enum=False): on PostgreSQL
# a native enum type would need ALTER TYPE in a migration for each new value.
# SQLite has no enum type, so nothing changes there.
# Sizes and offsets in bytes can pass 2 GiB: BIGINT on PostgreSQL, where
# INTEGER is 32 bits; SQLite's INTEGER already holds 64.
BYTES = BigInteger().with_variant(Integer(), "sqlite")


class Protocol(StrEnum):
    ssh = "ssh"
    smb = "smb"
    winrm = "winrm"
    local = "local"
    # For sources not reachable inbound. The Go push-agent dials *out* to
    # this app (solving the firewall/NAT problem) and holds that connection
    # open; the connector then sends live list/fetch commands down it on
    # demand — see collectors/agent.py and app/agent_registry.py.
    # Deliberately not a proactive sync: every open is a fresh read and no
    # file content is kept, just relayed through the agent's connection
    # instead of a direct SSH/SMB/WinRM dial.
    agent = "agent"


class RuleType(StrEnum):
    include = "include"
    exclude = "exclude"


class PatternKind(StrEnum):
    glob = "glob"
    regex = "regex"


class SeverityLevel(StrEnum):
    error = "error"
    warning = "warning"
    info = "info"
    debug = "debug"


# AUTOINCREMENT on every table a RoleGrant (or another row) can point at by
# id: plain SQLite INTEGER PRIMARY KEY reuses the highest id after a delete,
# so a stale grant, index row or alert left behind for a deleted row would
# silently attach to whatever row got that id next.
NO_ID_REUSE = {"sqlite_autoincrement": True}


class Customer(SQLModel, table=True):
    __table_args__ = NO_ID_REUSE

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)

    sources: list["Source"] = Relationship(back_populates="customer")
    folders: list["Folder"] = Relationship(back_populates="customer")


class Folder(SQLModel, table=True):
    """Purely organizational grouping of a customer's sources (and other
    folders) into an arbitrarily nested tree, for both browsing and RBAC
    scoping (see auth/rbac.py). A folder always belongs to exactly one
    customer — folders don't span customers — and nests only within that
    same customer."""

    __table_args__ = NO_ID_REUSE

    id: int | None = Field(default=None, primary_key=True)
    name: str
    customer_id: int = Field(foreign_key="customer.id")
    parent_folder_id: int | None = Field(default=None, foreign_key="folder.id")

    customer: Customer = Relationship(back_populates="folders")
    parent_folder: Optional["Folder"] = Relationship(
        back_populates="child_folders",
        sa_relationship_kwargs={"remote_side": "Folder.id"},
    )
    child_folders: list["Folder"] = Relationship(back_populates="parent_folder")
    sources: list["Source"] = Relationship(back_populates="folder")


class Source(SQLModel, table=True):
    __table_args__ = NO_ID_REUSE

    id: int | None = Field(default=None, primary_key=True)
    name: str
    customer_id: int | None = Field(default=None, foreign_key="customer.id")
    # Optional — a source can sit directly under its customer with no
    # folder, for simple setups that don't need grouping.
    folder_id: int | None = Field(default=None, foreign_key="folder.id")
    protocol: Protocol = Field(sa_type=Enum(Protocol, native_enum=False))
    host: str
    port: int | None = None
    # Encrypted at rest via app.crypto (SSH key, SMB/WinRM password, etc.);
    # null for the local protocol, which needs no credential.
    credential_ref: str | None = None
    # When the credential was last set, for its age; None when it
    # was set before 0.7 or there is none.
    credential_updated_at: datetime | None = None
    base_path: str
    # Two or more {"label", "path"} entries when the source reads several
    # folders (see app/source_roots.py), else null. base_path then
    # mirrors the first root's path.
    roots: list[dict] | None = Field(default=None, sa_column=Column(JSON))
    # WinRM only: "https" or "http". Null keeps the pre-0.5.0 rule of
    # inferring it from the port (HTTPS on 5986 or no port, HTTP otherwise).
    winrm_scheme: str | None = None
    # WinRM only: the PowerShell session configuration (JEA endpoint)
    # to connect to. Set, the connector speaks PSRP and calls only the
    # reference read-only role's functions (docs/examples/jea); null keeps
    # the WinRS shell, which needs remote-shell rights.
    winrm_configuration: str | None = None
    # PEM CA certificate(s) trusted for this source's TLS listener (WinRM
    # over HTTPS) -- internal PKI or a self-signed certificate, without a
    # server-wide REQUESTS_CA_BUNDLE. Public data, not a secret.
    tls_ca_pem: str | None = None
    # SMB only: refuse a session whose messages aren't signed, and ask for
    # SMB 3 encryption (refused by a server that can't encrypt). Signing,
    # which smbprotocol always asked for, is on by default; turning it off
    # is for a server that can't sign, and the source's page warns about it.
    smb_require_signing: bool = True
    smb_encrypt: bool = False
    enabled: bool = True
    is_system: bool = False
    # Push-agent (protocol=agent) enrollment: only the SHA-256 hash of the
    # enrollment token is stored (same rationale as password/session-token
    # hashing) — the plaintext is shown exactly once, when generated, via
    # POST /sources/{id}/agent-token. Null for every other protocol.
    agent_token_hash: str | None = None
    # Updated whenever the agent's connection is established or sends a
    # response — purely informational for the admin UI ("last seen"); live
    # connection state itself lives in app.agent_registry, not the DB, since
    # it's inherently per-process and shouldn't survive a restart.
    agent_last_seen_at: datetime | None = None
    # The OS the agent says it runs on (Go's runtime.GOOS: "windows",
    # "linux", ...), sent on every connect. Decides whether rules are
    # matched case-insensitively, as for SMB/WinRM. Null until an agent
    # that reports it (0.5.1 or later) has connected.
    agent_os: str | None = None
    # The agent's own version, from the X-PerchTail-Agent-Version header it
    # sends on connect. Null until an agent that reports it (0.6 or
    # later) has connected.
    agent_version: str | None = None
    # What the agent says it can do beyond the basic commands, from the
    # X-PerchTail-Agent-Features header it sends on connect:
    # comma-separated, "redaction/1" when it redacts on its host. Kept so the
    # UI can say an agent doesn't redact on the host while it's offline too;
    # whether a request is redacted on the agent goes by the live
    # connection's features (app.agent_registry), never by this. Null until
    # an agent has connected, and for an agent that announces nothing.
    agent_features: str | None = None
    # Remote upgrades (app/agent_upgrades.py): this source's own
    # policy -- "inherit" (follow Settings -> Agents), "off", "manual" or
    # "automatic" -- and its consecutive failed upgrades. At the failure
    # limit automatic upgrades skip it until an admin resumes it.
    agent_upgrade_policy: str = Field(
        default="inherit", sa_column_kwargs={"server_default": "inherit"}
    )
    agent_upgrade_failures: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    # Reachability, shared by everyone: "ok" or "failing", when it was
    # last known, and the public reason when failing (never the raw error).
    # Set by the background check and by every real operation on the source
    # (app/source_status.py). Null until first known; agent sources use the
    # live connection instead.
    status: str | None = None
    status_checked_at: datetime | None = None
    status_message: str | None = None
    # Background-check backoff: consecutive failed background checks,
    # and until when they're skipped. Reset by any success.
    check_failures: int = 0
    check_backoff_until: datetime | None = None
    # File-name index (app/name_index.py): names, sizes and times of the
    # source's rule-visible files, never content. On by default; off here
    # leaves the source out (and drops what was indexed).
    name_index_enabled: bool = True
    name_indexed_at: datetime | None = None
    name_index_files: int | None = None
    # Why the last pass failed or stopped short; None when it went to the end.
    name_index_message: str | None = None

    customer: Customer | None = Relationship(back_populates="sources")
    folder: Folder | None = Relationship(back_populates="sources")
    rules: list["Rule"] = Relationship(
        back_populates="source",
        sa_relationship_kwargs={"order_by": "Rule.order", "cascade": "all, delete-orphan"},
    )


class Rule(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="source.id")
    order: int
    type: RuleType = Field(sa_type=Enum(RuleType, native_enum=False))
    pattern: str
    pattern_kind: PatternKind = Field(
        default=PatternKind.glob, sa_type=Enum(PatternKind, native_enum=False)
    )
    notes: str | None = None

    source: Source = Relationship(back_populates="rules")


class SeverityPattern(SQLModel, table=True):
    """Admin-configurable line-highlighting rule for the Viewer — display-only, never affects what's
    readable/fetchable the way `Rule` does. Matching itself runs client-side
    (see frontend/src/lib/severity-highlighting.ts); this table is pure
    config storage + CRUD.

    `source_id` null means a global default pattern; set means a
    per-source override. A source's own patterns fully replace the global
    set when it has any at all (not merged with it) — same "override, not
    merge" simplicity as choosing not to invent new fallback rules, see the
    effective-set resolution in app/api/severity_patterns.py."""

    __tablename__ = "severity_pattern"

    id: int | None = Field(default=None, primary_key=True)
    source_id: int | None = Field(default=None, foreign_key="source.id")
    level: SeverityLevel = Field(sa_type=Enum(SeverityLevel, native_enum=False))
    pattern: str
    pattern_kind: PatternKind = Field(
        default=PatternKind.glob, sa_type=Enum(PatternKind, native_enum=False)
    )
    enabled: bool = True
    # Whether a match also tints the whole line, not just the matched
    # substring -- traditionally wanted for error/fatal-style markers, not
    # for a routine info/debug token.
    highlight_line: bool = False
    # Separate from `enabled`: whether this pattern's matches are included
    # when stepping through "next problem" navigation. A pattern can be
    # visually highlighted without cluttering that step-through, or vice
    # versa -- deliberately not reusing `enabled` for both meanings.
    include_in_navigation: bool = True


class RedactionRule(SQLModel, table=True):
    """A redaction rule (app/redaction_rules.py): what the
    redaction engine (app/redaction) replaces in file content before it
    leaves the server, when redaction is on (the `redaction_enabled` system
    setting). Only super admins configure them, and they apply to everyone.

    `source_id` null is a system rule, which applies to every source; set,
    a source's own rule. A built-in rule has a `detector` (one of
    app.redaction.DETECTOR_NAMES; seeded once, disabled, never deleted); a
    custom rule has an RE2 `pattern`, the capture group to replace
    (`secret_group`, null for the whole match) and the longest match it can
    make in bytes (`max_length`). A source can turn a system rule off with a
    SourceRedactionOverride.

    The engine labels each replacement `[redacted: <name>]`, so names are
    short and unique in their scope."""

    __tablename__ = "redaction_rule"
    __table_args__ = NO_ID_REUSE

    id: int | None = Field(default=None, primary_key=True)
    source_id: int | None = Field(default=None, foreign_key="source.id", index=True)
    name: str
    detector: str | None = None
    pattern: str | None = None
    secret_group: int | None = None
    max_length: int | None = None
    enabled: bool = False
    order: int = 0
    notes: str | None = None


class SourceRedactionOverride(SQLModel, table=True):
    """A source turning one system redaction rule off: the source's
    effective rules are the enabled system rules it doesn't turn off, then
    its own enabled rules."""

    __tablename__ = "source_redaction_override"

    source_id: int = Field(foreign_key="source.id", primary_key=True)
    rule_id: int = Field(foreign_key="redaction_rule.id", primary_key=True)
    disabled: bool = True


class FileNameEntry(SQLModel, table=True):
    """One rule-visible file of a source, in the file-name index: its
    path, size and modification time as the last listing saw them. Never any
    content. The `file_name_fts` FTS5 table (trigram tokenizer, see
    app/name_index_store.py) indexes `path` for substring search."""

    __tablename__ = "file_name_entry"
    __table_args__ = (UniqueConstraint("source_id", "path", name="uq_file_name_entry_source_path"),)

    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="source.id", index=True)
    path: str
    size: int = Field(sa_type=BYTES)
    mtime: float | None = None
    seen_at: datetime


class Alert(SQLModel, table=True):
    """Live alerts (app/alerts.py): a webhook is called when lines
    matching `query` are written to files the alert watches. Each pass reads
    only what was appended to those files since the last pass, the way Tail
    does, so nothing of their content is kept.

    Scope: `source_id`, `folder_id` (and every folder below it) or
    `customer_id`, at most one of them; none means every source the owner
    can view. It's resolved at each pass against the owner's current access,
    so revoking it stops the alert without editing it. Within the scope,
    `file_glob` (default `**/*.log`) picks the files, among those the
    file-name index lists; compressed files and archives are never read.

    `query` is plain text matched anywhere in a line, ignoring case, or a
    regular expression (RE2, linear time) when `regex` is set.

    Delivery: matches go to the alert's notification channels (AlertChannel,
    one to five, all the owner's), one delivery per channel
    (NotificationDelivery); a failed one is retried with backoff for up to
    an hour, then counted in `failed_deliveries` with `last_error`, here and
    on its channel, and the alert moves on."""

    __tablename__ = "alert"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id")
    name: str
    query: str
    regex: bool = False
    source_id: int | None = Field(default=None, foreign_key="source.id")
    folder_id: int | None = Field(default=None, foreign_key="folder.id")
    customer_id: int | None = Field(default=None, foreign_key="customer.id")
    file_glob: str = "**/*.log"
    enabled: bool = True
    last_checked_at: datetime | None = None
    last_fired_at: datetime | None = None
    failed_deliveries: int = 0
    last_error: str | None = None
    created_at: datetime


class AlertFileState(SQLModel, table=True):
    """Where an alert has read each file up to: the byte `offset` of the
    next unread line, and a hash of the file's first bytes (`head`) to tell
    a rotated or rewritten file (same path, new content) from one that
    only grew. A file first seen starts at its end."""

    __tablename__ = "alert_file_state"

    alert_id: int = Field(foreign_key="alert.id", primary_key=True)
    source_id: int = Field(foreign_key="source.id", primary_key=True)
    file_path: str = Field(primary_key=True)
    offset: int = Field(default=0, sa_type=BYTES)
    head: str | None = None
    checked_at: datetime | None = None


class ChannelKind(StrEnum):
    webhook = "webhook"
    email = "email"
    slack = "slack"


class NotificationChannel(SQLModel, table=True):
    """Where notifications go (app/notifications/): a channel of one owner,
    used by their alerts. `kind` says how it sends; `config_encrypted` is
    what it needs to, Fernet-encrypted (app/crypto.py) and never returned by
    the API: for a `webhook`, the URL, whose path or query often carries the
    receiver's secret; for an `email`, the JSON list of the ids of its
    recipients, PerchTail users. `include_names` and `include_lines` say whether
    source names, file paths and matching lines go out; a `webhook` always
    sends both, as alerts always did. `system` channels receive PerchTail's
    own events and are a super admin's only. The delivery state
    (`last_delivered_at`, `last_error`, `failed_deliveries`) is the
    channel's own, next to the alert's."""

    __tablename__ = "notification_channel"
    __table_args__ = NO_ID_REUSE

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    name: str
    kind: str = ChannelKind.webhook.value
    enabled: bool = True
    system: bool = False
    config_encrypted: str = Field(sa_column=Column("config", String, nullable=False))
    include_names: bool = True
    include_lines: bool = True
    last_delivered_at: datetime | None = None
    last_error: str | None = None
    failed_deliveries: int = 0
    created_at: datetime
    updated_at: datetime


class AlertChannel(SQLModel, table=True):
    """An alert's notification channels: one to five, all of its owner."""

    __tablename__ = "alert_channel"

    alert_id: int = Field(foreign_key="alert.id", primary_key=True)
    channel_id: int = Field(foreign_key="notification_channel.id", primary_key=True, index=True)


class NotificationDelivery(SQLModel, table=True):
    """A notification waiting to be sent or retried, to one channel. Sent
    right away; when that fails, retried with backoff until it succeeds or
    is an hour old, then dropped and counted on the channel (and the
    alert). `alert_id` is the alert whose matches it carries;
    `recipient_user_id`, for an email channel, the one user it goes to
    (no foreign key: a deleted user's deliveries are dropped at send)."""

    __tablename__ = "notification_delivery"

    id: int | None = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="notification_channel.id", index=True)
    alert_id: int | None = Field(default=None, foreign_key="alert.id", index=True)
    recipient_user_id: int | None = None
    # A system event's delivery (app/notifications/events.py): the event it
    # announces, and for a system email channel the one address it goes to,
    # encrypted (app/crypto.py). Empty for an alert's.
    event: str | None = None
    recipient_address_encrypted: str | None = None
    payload: dict = Field(sa_column=Column("payload", JSON, nullable=False))
    created_at: datetime
    attempts: int = 0
    next_attempt_at: datetime


class NotificationSubscription(SQLModel, table=True):
    """A system channel's subscription to one of PerchTail's own events
    (app/notifications/events.py, EVENTS). Only system channels have
    subscriptions; none by default."""

    __tablename__ = "notification_subscription"

    channel_id: int = Field(foreign_key="notification_channel.id", primary_key=True)
    event: str = Field(primary_key=True)


class NotificationEventState(SQLModel, table=True):
    """Where a system event stands for one subject (`global`, or
    `source:<id>`): open (`active`) since `first_at`, last announced at
    `last_notified_at` (None while not announced yet), closed at
    `resolved_at`. `fingerprint` tells a new occurrence from the same one
    (the broken audit row, the version, the weak key's HMAC); `data` is
    what its messages say (ids, a short reason, versions), never content."""

    __tablename__ = "notification_event_state"
    __table_args__ = (UniqueConstraint("event", "subject", name="uq_notification_event_state"),)

    id: int | None = Field(default=None, primary_key=True)
    event: str
    subject: str
    active: bool = False
    first_at: datetime
    last_notified_at: datetime | None = None
    resolved_at: datetime | None = None
    fingerprint: str | None = None
    data: dict = Field(default_factory=dict, sa_column=Column("data", JSON, nullable=False))


class UpdateCheckState(SQLModel, table=True):
    """The last result of the release check (app/update_check.py).
    Singleton by convention, like AuditChainState. Keeps the ETag so a
    check that finds nothing new is a 304 and doesn't count against
    GitHub's unauthenticated rate limit."""

    __tablename__ = "update_check_state"

    id: int | None = Field(default=None, primary_key=True)
    etag: str | None = None
    latest_version: str | None = None
    latest_name: str | None = None
    latest_url: str | None = None
    latest_published_at: datetime | None = None
    last_checked_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    # The newest version already logged as update_check.available, so it's
    # logged once per release, not once a day.
    notified_version: str | None = None
    # latest_version's image digest from its signed perchtail-image.json, and
    # the release key that signed it ("primary" or "reserve"); both None
    # until the manifest has been verified (app/release_keys.py).
    latest_digest: str | None = None
    latest_verified_with: str | None = None


class JobRun(SQLModel, table=True):
    """The last run of each scheduled job (app/jobs.py), so a job that
    fails or never runs shows, and one overdue after a restart runs soon
    instead of waiting a full interval. last_error never holds a URL."""

    __tablename__ = "job_run"

    job_id: str = Field(primary_key=True)
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    last_success_at: datetime | None = None
    last_ok: bool | None = None
    last_error: str | None = None
    last_duration_ms: int | None = None


class AgentUpgradeRun(SQLModel, table=True):
    """One attempt to upgrade a push agent from the portal (
    app/agent_upgrades.py), from the request to how it ended. The agent's
    progress updates the row; it only succeeds once the agent reconnects
    reporting the new version. Deleted with its source."""

    __tablename__ = "agent_upgrade_run"

    id: int | None = Field(default=None, primary_key=True)
    source_id: int = Field(foreign_key="source.id", index=True)
    # The id of the "upgrade" command, which the agent's progress refers to.
    command_id: str = Field(index=True, unique=True)
    from_version: str | None = None
    to_version: str
    # Null when the schedule asked (trigger "automatic").
    requested_by_user_id: int | None = None
    trigger: str  # manual | automatic
    started_at: datetime
    # The last news from the agent, for the timeout.
    updated_at: datetime
    finished_at: datetime | None = None
    # requested | accepted | downloading | installing | restarting, then
    # succeeded | failed | refused | too_old | timeout.
    status: str = Field(index=True)
    message: str | None = None
    # This failure reached the failure limit: automatic upgrades of the
    # source stopped here.
    suspended_source: bool = False


class SystemSetting(SQLModel, table=True):
    """Deployment-wide feature toggles, admin-configurable from Settings ->
    System (see app/api/system_settings.py) rather than only via an env var
    and a redeploy. Key-value rather than dedicated columns so a new setting
    slots in without its own migration each time. Missing key == default,
    defined in code (app/system_settings.py: BOOL_DEFAULTS, INT_DEFAULTS and
    CHOICE_DEFAULTS), not stored — so shipping a new setting
    doesn't require backfilling every existing deployment's rows."""

    __tablename__ = "system_setting"

    key: str = Field(primary_key=True)
    value: str


class SmtpSettings(SQLModel, table=True):
    """The system SMTP server, set by a super admin from Settings ->
    Email (app/api/smtp_settings.py) and used by app/email_delivery.py.
    Singleton by convention, like MonitoringToken. Nothing is sent while
    there's no row or `enabled` is false. TLS is always on: `security` is
    "starttls" (upgrade on connect, port 587) or "tls" (implicit TLS, 465).
    The password is Fernet-encrypted like Source.credential_ref, never
    returned by the API and never logged or audited."""

    __tablename__ = "smtp_settings"

    id: int | None = Field(default=None, primary_key=True)
    host: str
    port: int
    security: str = "starttls"
    # Null for a relay that takes mail without authentication.
    username: str | None = None
    password_encrypted: str | None = None
    from_address: str
    from_name: str | None = "PerchTail"
    # PEM CA certificates trusted on top of the system's, for an internal PKI.
    tls_ca_pem: str | None = None
    enabled: bool = False
    updated_at: datetime


class MonitoringToken(SQLModel, table=True):
    """A single, deployment-wide bearer token gating the detailed health
    endpoint (GET /monitoring/health, see app/api/monitoring.py) — a
    monitoring system like Zabbix can't do an interactive cookie-session
    login, so this is deliberately separate from user auth. Only the
    SHA-256 hash is stored, same "hash at rest, plaintext shown once"
    pattern as Source.agent_token_hash and session tokens; generating a
    new one invalidates whatever token was issued before. Singleton by
    convention (at most one row) rather than a dedicated key-value slot,
    since it's a credential, not a feature toggle -- SystemSetting's
    get_bool/set_bool shape doesn't fit a secret."""

    __tablename__ = "monitoring_token"

    id: int | None = Field(default=None, primary_key=True)
    token_hash: str
    created_at: datetime
