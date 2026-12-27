import unicodedata
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import Session, select

from app import alerts, backup, key_strength, password_policy, system_settings
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth import password_reset, sessions
from app.auth.models import GlobalCapability, TemporaryGrant, User
from app.auth.rbac import forbidden, record_temporary_revoked, require_global_capability
from app.config import get_settings
from app.db import database_tls_not_verified, get_session
from app.models import Protocol, Source
from app.source_roots import HARD_MAX_ROOTS, max_roots
from app.timeutils import utcnow

router = APIRouter(prefix="/system-settings", tags=["system-settings"], route_class=ReleasingRoute)

require_manage = require_global_capability(
    GlobalCapability.manage_system_settings, get_current_active_user
)


ExplorerSort = Literal["name_asc", "name_desc", "mtime_desc", "mtime_asc", "size_desc"]
# How often Tail polls an open file: a System setting, not each
# user's, so sources see a known load.
TailIntervalSeconds = Literal[1, 2, 5, 10]


class SystemSettingsPublic(BaseModel):
    audit_view_enabled: bool
    audit_retention_days: int
    # Whether listing a folder below a source's root is audited.
    audit_folder_listings: bool
    source_max_roots: int
    connections_view_switchable: bool
    connections_view_default: Literal["list", "tree"]
    update_check_enabled: bool
    # Password policy (app/password_policy.py).
    password_min_length: int
    password_max_length: int
    password_reject_simple: bool
    password_reject_personal: bool
    password_history: int
    password_required_classes: int
    password_max_age_days: int
    # Explorer.
    explorer_sort_default: ExplorerSort
    explorer_refresh_seconds: int
    tail_interval_seconds: int
    # Background source check, minutes; 0 = off.
    source_check_minutes: int
    # File-name index.
    name_index_enabled: bool
    name_index_minutes: int
    # Live alerts.
    alerts_interval_seconds: int
    # Credential age warning; 0 = off.
    credential_max_age_days: int
    # Server-side limits (app/limits.py).
    concurrency_global: int
    concurrency_per_source: int
    concurrency_user_transfers: int
    # Listing cap.
    listing_max_entries: int
    # Files above this many MB open at their end in the viewer; 0 = off.
    open_from_end_mb: int
    # Scheduled backup (app/backup.py), hours; 0 = off.
    backup_interval_hours: int
    # Redaction: changed by super admins only.
    redaction_enabled: bool
    redaction_downloads: bool
    redaction_download_suffix: bool
    # MFA for every local account (app/auth/mfa_policy.py).
    require_mfa_local_accounts: bool
    # Password recovery by email (app/auth/password_reset.py):
    # changed by super admins only.
    password_reset_enabled: bool
    password_reset_minutes: int
    # Sign-in security: words no password may contain, and how long an
    # unused session lasts (0 = no limit).
    password_context_words: list[str]
    session_idle_minutes: int
    # How long a session lasts from its sign-in, in hours, and whether that
    # is SESSION_TTL_HOURS (`environment`, nothing stored yet) or the value
    # stored here (`setting`).
    session_lifetime_hours: int
    session_lifetime_source: Literal["environment", "setting"]
    # The most sessions one user may have (0 = no limit), and what a sign-in
    # past it does.
    session_max_per_user: int
    session_limit_action: Literal["end_oldest", "refuse"]
    # Shown on the sign-in page as plain text; empty = no banner. Changed by
    # super admins only.
    signin_banner_text: str
    # Temporary access: changed by super admins only.
    temporary_access_enabled: bool
    # The longest temporary access an admin may give, in hours.
    temporary_access_max_hours: int
    # Live alerts as a whole: changed by super admins only.
    alerts_enabled: bool
    # System event notifications as a whole: changed by super admins only.
    system_notifications_enabled: bool
    # Why it can't be turned on or doesn't work now (email not set up and
    # on, PUBLIC_BASE_URL not https), or null when it can.
    password_reset_unavailable: str | None
    # The one-click server upgrade's switch: changed by super admins only,
    # and locked off while ONE_CLICK_UPGRADE=off (the stored value is kept).
    one_click_upgrade_enabled: bool
    one_click_upgrade_locked: bool


class BackupPublic(BaseModel):
    """One backup in BACKUP_DIR. Listed only: never downloadable."""

    name: str
    created_at: datetime
    size_bytes: int
    reason: str


# Ranges for the server-side limits and the file-name index interval:
# defined once, in app/system_settings.py, which also clamps stored values.
_GLOBAL_MIN, _GLOBAL_MAX = system_settings.INT_BOUNDS["concurrency_global"]
_PER_SOURCE_MIN, _PER_SOURCE_MAX = system_settings.INT_BOUNDS["concurrency_per_source"]
_USER_MIN, _USER_MAX = system_settings.INT_BOUNDS["concurrency_user_transfers"]
_INDEX_MIN, _INDEX_MAX = system_settings.INT_BOUNDS["name_index_minutes"]
# Listing cap: below an agent's own cap (collectors/agent.py).
LISTING_MAX_ENTRIES_MIN = 100
LISTING_MAX_ENTRIES_MAX = 20000
# Opening large files at their end: 0 (off) to 100000 MB.
OPEN_FROM_END_MB_MAX = 100_000


# How long an unused session may last, in minutes: 0 (no limit), or
# SESSION_IDLE_MIN_MINUTES to SESSION_IDLE_MAX_MINUTES.
SESSION_IDLE_MIN_MINUTES = 5
SESSION_IDLE_MAX_MINUTES = 720

# How long a session lasts from its sign-in, in hours.
SESSION_LIFETIME_MIN_HOURS, SESSION_LIFETIME_MAX_HOURS = system_settings.SESSION_LIFETIME_BOUNDS
# The most sessions one user may have: 0 (no limit) to SESSION_MAX_PER_USER_MAX.
SESSION_MAX_PER_USER_MAX = system_settings.INT_BOUNDS["session_max_per_user"][1]
# The sign-in banner: at most SIGNIN_BANNER_MAX_CHARS once trimmed. The
# request may carry a little more (spaces at the ends, \r\n line breaks).
SIGNIN_BANNER_MAX_CHARS = 2000
SIGNIN_BANNER_MAX_SENT = 4000

# The longest temporary access an admin may give, in hours.
TEMPORARY_ACCESS_MIN_HOURS = 1
TEMPORARY_ACCESS_MAX_HOURS = 2160


# The shortest audit retention allowed, in days; 0 (keep forever) is also
# accepted. Lowering the retention, which deletes evidence sooner, is for
# super admins only.
AUDIT_RETENTION_MIN_DAYS = 90
# Settings whose value is a secret: the audit entry says they changed,
# never what to.
SECRET_SETTINGS: frozenset[str] = frozenset()


# The most temporary grants one request turning temporary access off can name.
MAX_REVOKE_TEMPORARY_GRANTS = 10_000


class SystemSettingsUpdate(BaseModel):
    audit_view_enabled: bool | None = None
    # 0 means "keep forever" -- see system_settings.INT_DEFAULTS's docstring.
    # Otherwise at least AUDIT_RETENTION_MIN_DAYS (checked in the endpoint,
    # so the message can say 0 is allowed too).
    audit_retention_days: int | None = Field(default=None, ge=0)
    audit_folder_listings: bool | None = None
    # Folders per source: 1 turns several folders off; 100 is the
    # hard cap (source_roots.HARD_MAX_ROOTS).
    source_max_roots: int | None = Field(default=None, ge=1, le=HARD_MAX_ROOTS)
    connections_view_switchable: bool | None = None
    connections_view_default: Literal["list", "tree"] | None = None
    update_check_enabled: bool | None = None
    password_min_length: int | None = Field(
        default=None, ge=password_policy.MIN_LENGTH_FLOOR, le=password_policy.MAX_LENGTH_CEILING
    )
    password_max_length: int | None = Field(
        default=None, ge=password_policy.MAX_LENGTH_FLOOR, le=password_policy.MAX_LENGTH_CEILING
    )
    password_reject_simple: bool | None = None
    password_reject_personal: bool | None = None
    # 0 = off; otherwise the current password and the N-1 before it.
    password_history: int | None = Field(default=None, ge=0, le=password_policy.MAX_HISTORY)
    # How many of lowercase, uppercase, digit, symbol; 0 = off.
    password_required_classes: int | None = Field(default=None, ge=0, le=4)
    # 0 = passwords don't expire.
    password_max_age_days: int | None = Field(
        default=None, ge=0, le=password_policy.MAX_AGE_DAYS_CEILING
    )
    explorer_sort_default: ExplorerSort | None = None
    # 0 = off; otherwise at least 5 s, so open folders can't hammer sources.
    explorer_refresh_seconds: int | None = Field(default=None, ge=0, le=3600)
    tail_interval_seconds: TailIntervalSeconds | None = None
    source_check_minutes: int | None = Field(default=None, ge=0, le=1440)
    name_index_enabled: bool | None = None
    # At least 15 minutes, so listings can't hammer the sources; at most a day.
    name_index_minutes: int | None = Field(default=None, ge=_INDEX_MIN, le=_INDEX_MAX)
    # At least 15 s (the scheduler's tick), at most an hour.
    alerts_interval_seconds: int | None = Field(default=None, ge=15, le=3600)
    credential_max_age_days: int | None = Field(default=None, ge=0, le=3650)
    concurrency_global: int | None = Field(default=None, ge=_GLOBAL_MIN, le=_GLOBAL_MAX)
    concurrency_per_source: int | None = Field(default=None, ge=_PER_SOURCE_MIN, le=_PER_SOURCE_MAX)
    concurrency_user_transfers: int | None = Field(default=None, ge=_USER_MIN, le=_USER_MAX)
    listing_max_entries: int | None = Field(
        default=None, ge=LISTING_MAX_ENTRIES_MIN, le=LISTING_MAX_ENTRIES_MAX
    )
    # 0 = every file opens whole.
    open_from_end_mb: int | None = Field(default=None, ge=0, le=OPEN_FROM_END_MB_MAX)
    # 0 = off; otherwise 1 hour to a week.
    backup_interval_hours: int | None = Field(default=None, ge=0, le=168)
    # Super admins only (_check_redaction_settings).
    redaction_enabled: bool | None = None
    redaction_downloads: bool | None = None
    redaction_download_suffix: bool | None = None
    # Super admins only, either way.
    require_mfa_local_accounts: bool | None = None
    # Super admins only (_check_password_reset); turning it on needs email
    # set up and on and PUBLIC_BASE_URL https.
    password_reset_enabled: bool | None = None
    password_reset_minutes: int | None = Field(
        default=None,
        ge=password_reset.MIN_MINUTES,
        le=password_reset.MAX_MINUTES,
    )
    # At most MAX_CONTEXT_WORDS words of CONTEXT_WORD_MIN to CONTEXT_WORD_MAX
    # characters (checked in the endpoint, which trims and dedupes them).
    password_context_words: list[str] | None = Field(default=None, max_length=200)
    # 0 = no limit; otherwise at least 5 minutes (checked in the endpoint).
    session_idle_minutes: int | None = Field(default=None, ge=0, le=SESSION_IDLE_MAX_MINUTES)
    # Longer than now, super admins only (_check_session_lifetime); shorter
    # also shortens the running sessions.
    session_lifetime_hours: int | None = Field(
        default=None, ge=SESSION_LIFETIME_MIN_HOURS, le=SESSION_LIFETIME_MAX_HOURS
    )
    # Raising it, turning it off (0) or changing the action to end_oldest,
    # super admins only (_check_session_limit). Lowering it doesn't end
    # sessions already open.
    session_max_per_user: int | None = Field(default=None, ge=0, le=SESSION_MAX_PER_USER_MAX)
    session_limit_action: Literal["end_oldest", "refuse"] | None = None
    # Super admins only (_check_signin_banner); trimmed, \r\n made \n, no
    # other control character (_signin_banner).
    signin_banner_text: str | None = Field(default=None, max_length=SIGNIN_BANNER_MAX_SENT)
    # Super admins only, either way (_check_temporary_access).
    temporary_access_enabled: bool | None = None
    # Not a setting: the temporary grants to revoke as the request turns
    # temporary access off (422 in any other request). Empty or left out,
    # none is; an id that isn't a running temporary grant is skipped. The
    # ones not named run to their end (_revoke_on_disable).
    revoke_temporary_grant_ids: list[int] | None = Field(
        default=None, max_length=MAX_REVOKE_TEMPORARY_GRANTS
    )
    # 1 hour to 90 days; temporary access already given keeps its expiry.
    temporary_access_max_hours: int | None = Field(
        default=None, ge=TEMPORARY_ACCESS_MIN_HOURS, le=TEMPORARY_ACCESS_MAX_HOURS
    )
    # Super admins only, either way (_check_alerts_enabled). Turning it off
    # drops the pending webhook calls; turning it on starts every alert at
    # the current end of its files (_switch_alerts).
    alerts_enabled: bool | None = None
    # Super admins only, either way (_check_system_notifications). Turning
    # it off drops the system events' pending deliveries; turning it on
    # announces again what is open (_switch_system_notifications).
    system_notifications_enabled: bool | None = None
    # Super admins only, either way; refused while ONE_CLICK_UPGRADE=off
    # (_check_one_click_upgrade).
    one_click_upgrade_enabled: bool | None = None


_PASSWORD_INTS = (
    "password_min_length",
    "password_max_length",
    "password_history",
    "password_required_classes",
    "password_max_age_days",
)
_CONCURRENCY_INTS = (
    "concurrency_global",
    "concurrency_per_source",
    "concurrency_user_transfers",
    "listing_max_entries",
    "open_from_end_mb",
)


def _read_all(session: Session) -> SystemSettingsPublic:
    lifetime, lifetime_source = system_settings.get_session_lifetime(session)
    return SystemSettingsPublic(
        session_lifetime_hours=lifetime,
        session_lifetime_source=lifetime_source,
        session_max_per_user=system_settings.get_int(session, "session_max_per_user"),
        session_limit_action=system_settings.get_choice(session, "session_limit_action"),
        signin_banner_text=system_settings.get_text(session, "signin_banner_text"),
        **system_settings.get_all_bool(session),
        audit_retention_days=system_settings.get_int(session, "audit_retention_days"),
        source_max_roots=max_roots(session),
        connections_view_default=system_settings.get_choice(session, "connections_view_default"),
        explorer_sort_default=system_settings.get_choice(session, "explorer_sort_default"),
        explorer_refresh_seconds=system_settings.get_int(session, "explorer_refresh_seconds"),
        tail_interval_seconds=system_settings.get_int(session, "tail_interval_seconds"),
        source_check_minutes=system_settings.get_int(session, "source_check_minutes"),
        name_index_minutes=system_settings.get_int(session, "name_index_minutes"),
        alerts_interval_seconds=system_settings.get_int(session, "alerts_interval_seconds"),
        credential_max_age_days=system_settings.get_int(session, "credential_max_age_days"),
        backup_interval_hours=system_settings.get_int(session, "backup_interval_hours"),
        password_reset_minutes=system_settings.get_int(session, "password_reset_minutes"),
        password_reset_unavailable=password_reset.unavailable_reason(session),
        one_click_upgrade_locked=get_settings().one_click_upgrade == "off",
        password_context_words=system_settings.get_list(session, "password_context_words"),
        session_idle_minutes=system_settings.get_int(session, "session_idle_minutes"),
        temporary_access_max_hours=system_settings.get_int(session, "temporary_access_max_hours"),
        **{key: system_settings.get_int(session, key) for key in _PASSWORD_INTS},
        **{key: system_settings.get_int(session, key) for key in _CONCURRENCY_INTS},
    )


@router.get("", response_model=SystemSettingsPublic)
def get_system_settings(
    # Readable by any authenticated user, not just admins: the frontend reads
    # some of these settings for everyone, not only for whoever can change
    # them.
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    return _read_all(session)


@router.get("/backups", response_model=list[BackupPublic])
def list_system_backups(user: User = Depends(require_manage)):
    """The backups in BACKUP_DIR, newest first, for Settings -> Backups and
    updates. Read-only: there is no way to download one, by design."""
    return [
        BackupPublic(
            name=info.name,
            created_at=info.created_at,
            size_bytes=info.size_bytes,
            reason=info.reason,
        )
        for info in backup.list_backups()
    ]


class SystemWarning(BaseModel):
    code: str
    message: str
    advice: str
    # The in-app help section that explains the fix (GET /help/sections/...),
    # opened by the warning's button; never a link to the public docs.
    help: str | None = None


# Each warning's help section (`<doc>` or `<doc>/<anchor>`), sent as its
# `help`: tests/test_help_links.py checks that each one exists in the help
# index for a super admin.
WARNING_HELP: dict[str, str] = {
    "weak_credential_encryption_key": "credential-key-rotation/running-it",
    "database_tls_not_verified": "configuration/postgresql",
    "mfa_local_accounts_off": "configuration/settings--sign-in-security",
    "winrm_deprecated": "source-setup/moving-a-winrm-source",
}

# Shorter than the startup log's hints (key_strength.WEAK_KEY_ADVICE,
# db.TLS_ADVICE): no file names, the warning's help section has the steps.
WEAK_KEY_WARNING_ADVICE = (
    "Generate a new key and change to it with python -m app.rotate_credential_key:"
    " replacing the value alone makes the stored credentials unreadable."
)
TLS_WARNING_ADVICE = (
    "Add sslmode=verify-full and sslrootcert=<the CA's certificate> to DATABASE_URL,"
    " then remove DATABASE_REQUIRE_VERIFIED_TLS=false."
)


def _warning(code: str, message: str, advice: str) -> SystemWarning:
    return SystemWarning(code=code, message=message, advice=advice, help=WARNING_HELP.get(code))


@router.get("/warnings", response_model=list[SystemWarning])
def list_system_warnings(
    user: User = Depends(require_manage), session: Session = Depends(get_session)
):
    """Problems with how this instance is set up that only its operator can
    fix, shown at the top of the Settings pages the web interface picks
    (frontend/src/lib/system-warnings.ts): a weak CREDENTIAL_ENCRYPTION_KEY,
    a database connection that doesn't verify the server's certificate,
    two-factor authentication not required of local accounts, WinRM sources
    (deprecated). Each names the help section that explains the fix."""
    warnings: list[SystemWarning] = []
    # No length or estimated bits here: manage_system_settings can be
    # delegated, and those numbers narrow the search for the root secret.
    # They are in the startup log, which is the operator's.
    if key_strength.is_weak(get_settings().credential_encryption_key):
        warnings.append(
            _warning(
                "weak_credential_encryption_key",
                "CREDENTIAL_ENCRYPTION_KEY is weaker than recommended.",
                WEAK_KEY_WARNING_ADVICE,
            )
        )
    # PostgreSQL reached without a verified certificate, which only
    # DATABASE_REQUIRE_VERIFIED_TLS=false allows (app/db.py). No host or
    # sslmode here: they are in the startup log.
    if database_tls_not_verified():
        warnings.append(
            _warning(
                "database_tls_not_verified",
                "The connection to the database doesn't verify its TLS certificate.",
                TLS_WARNING_ADVICE,
            )
        )
    if not system_settings.get_bool(session, "require_mfa_local_accounts"):
        warnings.append(
            _warning(
                "mfa_local_accounts_off",
                "Two-factor authentication isn't required of every local account.",
                "A super admin can require it under Settings → Sign-in security."
                " Administrators always need it; SSO accounts use their identity provider's.",
            )
        )
    # WinRM is deprecated: it keeps working through 1.x and goes in a later
    # major release. Only the count, not the names: delegated admins see
    # this banner whatever their source grants.
    winrm_sources = session.exec(
        select(func.count()).select_from(Source).where(Source.protocol == Protocol.winrm)
    ).one()
    if winrm_sources:
        noun = "source uses" if winrm_sources == 1 else "sources use"
        warnings.append(
            _warning(
                "winrm_deprecated",
                f"{winrm_sources} {noun} WinRM, which is deprecated.",
                "It keeps working in 1.x; move these sources to the push agent, SMB or OpenSSH.",
            )
        )
    return warnings


@router.patch("", response_model=SystemSettingsPublic)
def update_system_settings(
    payload: SystemSettingsUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    # exclude_unset still lets an explicit `null` through (it was "set", just
    # to nothing) -- filter those out rather than passing None on to
    # set_int/set_bool, which would stringify it into a value the getters
    # can't parse back (int("None") raises) on every read after this.
    changed = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    revoke_ids = changed.pop("revoke_temporary_grant_ids", None)
    before = _read_all(session).model_dump()
    if "signin_banner_text" in changed:
        changed["signin_banner_text"] = _signin_banner(changed["signin_banner_text"])
    _check_signin_banner(user, before["signin_banner_text"], changed)
    _check_session_lifetime(user, before["session_lifetime_hours"], changed)
    _check_session_limit(user, before, changed)
    _check_temporary_access(user, before["temporary_access_enabled"], changed, revoke_ids)
    _check_redaction_settings(user, changed)
    _check_audit_retention(user, before["audit_retention_days"], changed)
    _check_audit_folder_listings(user, before["audit_folder_listings"], changed)
    _check_session_idle(user, before["session_idle_minutes"], changed)
    _check_require_mfa(user, before["require_mfa_local_accounts"], changed)
    _check_alerts_enabled(user, before["alerts_enabled"], changed)
    _check_system_notifications(user, before["system_notifications_enabled"], changed)
    _check_one_click_upgrade(user, before["one_click_upgrade_enabled"], changed)
    _check_password_reset(user, before, changed)
    min_length = changed.get(
        "password_min_length", system_settings.get_int(session, "password_min_length")
    )
    max_length = changed.get(
        "password_max_length", system_settings.get_int(session, "password_max_length")
    )
    if 0 < changed.get("session_idle_minutes", 0) < SESSION_IDLE_MIN_MINUTES:
        raise HTTPException(
            status_code=422,
            detail=f"End unused sessions after {SESSION_IDLE_MIN_MINUTES} minutes at least,"
            " or 0 for no limit",
        )
    if "password_context_words" in changed:
        changed["password_context_words"] = _context_words(changed["password_context_words"])
    if 0 < changed.get("explorer_refresh_seconds", 0) < 5:
        raise HTTPException(
            status_code=422, detail="Refresh open folders every 5 seconds at least, or 0 for off"
        )
    if min_length > max_length:
        raise HTTPException(
            status_code=422,
            detail="The minimum password length can't be above the maximum",
        )
    per_source = changed.get(
        "concurrency_per_source", system_settings.get_int(session, "concurrency_per_source")
    )
    overall = changed.get(
        "concurrency_global", system_settings.get_int(session, "concurrency_global")
    )
    if per_source > overall:
        raise HTTPException(
            status_code=422,
            detail="The limit per source can't be above the limit for the whole server",
        )
    for key in system_settings.INT_DEFAULTS:
        if key in changed:
            system_settings.set_int(session, key, changed[key])
    # Iterates BOOL_DEFAULTS itself, not a hardcoded tuple of key names, so a
    # future bool SystemSetting can't be added to BOOL_DEFAULTS/the two
    # Pydantic models above and then silently no-op here because someone
    # forgot to also list it in a third place.
    for key in system_settings.BOOL_DEFAULTS:
        if key in changed:
            system_settings.set_bool(session, key, changed[key])
    for key in system_settings.CHOICE_DEFAULTS:
        if key in changed:
            system_settings.set_choice(session, key, changed[key])
    for key in system_settings.LIST_DEFAULTS:
        if key in changed:
            system_settings.set_list(session, key, changed[key])
    for key in system_settings.TEXT_DEFAULTS:
        if key in changed:
            system_settings.set_text(session, key, changed[key])
    shortened = None
    if "session_lifetime_hours" in changed:
        hours = changed["session_lifetime_hours"]
        system_settings.set_session_lifetime(session, hours)
        # Shorter: the running sessions end by the new lifetime too, counted
        # from their sign-in. Longer: they keep the expiry they had.
        if hours < before["session_lifetime_hours"]:
            shortened = sessions.shorten_sessions(session, hours)
    # Lowering or turning off "don't reuse" drops the hashes it no longer
    # needs right away, not at each account's next change.
    if "password_history" in changed:
        password_policy.trim_all_history(session, changed["password_history"])
    if revoke_ids is not None:
        _revoke_on_disable(session, user, revoke_ids)
    metadata = _changes(changed, before)
    dropped = _switch_alerts(session, before["alerts_enabled"], changed)
    if dropped is not None:
        metadata["dropped_deliveries"] = dropped
    dropped_system = _switch_system_notifications(
        session, before["system_notifications_enabled"], changed
    )
    if dropped_system is not None:
        metadata["dropped_system_deliveries"] = dropped_system
    if shortened is not None:
        metadata["sessions_shortened"] = shortened
    record_audit_event(
        session,
        user_id=user.id,
        action="system_settings.update",
        target_type="system_settings",
        metadata=metadata,
    )
    session.commit()
    return _read_all(session)


def _context_words(words: list[str]) -> list[str]:
    """The password_context_words to store: trimmed, without duplicates (in
    any case), in the order given; 422 when one is too short or too long,
    or there are too many."""
    kept: list[str] = []
    seen: set[str] = set()
    for word in words:
        word = word.strip()
        if not word:
            continue
        # Stored one per line: a line break inside a word would split it
        # into others that never passed these checks.
        if len(word.splitlines()) != 1:
            raise HTTPException(status_code=422, detail="A word can't contain a line break")
        if not (password_policy.CONTEXT_WORD_MIN <= len(word) <= password_policy.CONTEXT_WORD_MAX):
            raise HTTPException(
                status_code=422,
                detail=f"Each word must be {password_policy.CONTEXT_WORD_MIN} to "
                f"{password_policy.CONTEXT_WORD_MAX} characters long",
            )
        if word.lower() not in seen:
            seen.add(word.lower())
            kept.append(word)
    if len(kept) > password_policy.MAX_CONTEXT_WORDS:
        raise HTTPException(
            status_code=422,
            detail=f"At most {password_policy.MAX_CONTEXT_WORDS} words",
        )
    return kept


def _changes(changed: dict, before: dict) -> dict:
    """What the audit entry records for each setting sent: its value before
    and after ({"old": ..., "new": ...}), or "changed" for a secret."""
    out: dict = {}
    for key, value in changed.items():
        if key in SECRET_SETTINGS:
            out[key] = "changed"
        else:
            out[key] = {"old": before.get(key), "new": value}
    return out


def _retention_rank(days: int) -> float:
    # 0 keeps entries forever: longer than any number of days.
    return float("inf") if days == 0 else days


def _check_audit_retention(user: User, current: int, changed: dict) -> None:
    """At least AUDIT_RETENTION_MIN_DAYS, or 0 for forever; and only a super
    admin may lower it, since that deletes evidence sooner. Raising it is
    open to whoever manages system settings."""
    if "audit_retention_days" not in changed:
        return
    days = changed["audit_retention_days"]
    if days != 0 and days < AUDIT_RETENTION_MIN_DAYS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Keep audit entries for at least {AUDIT_RETENTION_MIN_DAYS} days, "
                "or 0 to keep them forever"
            ),
        )
    if _retention_rank(days) < _retention_rank(current) and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can shorten how long audit entries are kept",
            reason="audit_retention_lowered",
            user=user,
        )


def _check_redaction_settings(user: User, changed: dict) -> None:
    """Redaction is configured by super admins only: it decides
    what everyone, super admins included, sees of file content."""
    if not user.role.is_super_admin and system_settings.REDACTION_SETTINGS & changed.keys():
        raise forbidden(
            "Only a super admin can change redaction settings",
            reason="redaction_settings_super_admin",
            user=user,
        )


def _check_audit_folder_listings(user: User, current: bool, changed: dict) -> None:
    """Turning folder-listing auditing off records less evidence, so only a
    super admin may do it, like shortening the retention. Turning it on is
    open to whoever manages system settings."""
    turning_off = current and changed.get("audit_folder_listings") is False
    if turning_off and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can turn off auditing of folder listings",
            reason="audit_folder_listings_disabled",
            user=user,
        )


def _check_session_idle(user: User, current: int, changed: dict) -> None:
    """Sessions may end sooner at anyone's say who manages system settings;
    letting them last longer unused, or never end for it (0), is a super
    admin's call, like shortening the audit retention."""
    new = changed.get("session_idle_minutes")
    if new is None or new == current or user.role.is_super_admin:
        return
    stricter = new > 0 and (current == 0 or new < current)
    if not stricter:
        raise forbidden(
            "Only a super admin can let unused sessions last longer or turn the limit off",
            reason="session_idle_longer",
            user=user,
        )


def _check_session_lifetime(user: User, current: int, changed: dict) -> None:
    """Sessions may be made to end sooner at anyone's say who manages system
    settings; letting them last longer is a super admin's call."""
    new = changed.get("session_lifetime_hours")
    if new is not None and new > current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can let sessions last longer",
            reason="session_lifetime_longer",
            user=user,
        )


def _session_limit_rank(maximum: int) -> float:
    # 0 is no limit: looser than any number.
    return float("inf") if maximum == 0 else maximum


def _check_session_limit(user: User, before: dict, changed: dict) -> None:
    """Lowering the most sessions per user, or refusing sign-ins past it, is
    open to whoever manages system settings; raising it, turning it off or
    ending the oldest sessions instead of refusing is a super admin's call."""
    if user.role.is_super_admin:
        return
    new_max = changed.get("session_max_per_user")
    looser_max = new_max is not None and _session_limit_rank(new_max) > _session_limit_rank(
        before["session_max_per_user"]
    )
    looser_action = (
        changed.get("session_limit_action") == "end_oldest"
        and before["session_limit_action"] != "end_oldest"
    )
    if looser_max or looser_action:
        raise forbidden(
            "Only a super admin can allow more sessions per user, turn the limit off,"
            " or end the oldest sessions instead of refusing",
            reason="session_limit_looser",
            user=user,
        )


def _signin_banner(text: str) -> str:
    """The sign-in banner to store: \\r\\n made \\n, trimmed at both ends;
    422 for any other control character or more than
    SIGNIN_BANNER_MAX_CHARS characters. Empty is no banner."""
    text = text.replace("\r\n", "\n").strip()
    if any(ch != "\n" and unicodedata.category(ch) == "Cc" for ch in text):
        raise HTTPException(
            status_code=422,
            detail="The sign-in banner can't contain control characters other than line breaks",
        )
    if len(text) > SIGNIN_BANNER_MAX_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"The sign-in banner can be {SIGNIN_BANNER_MAX_CHARS} characters at most",
        )
    return text


def _check_signin_banner(user: User, current: str, changed: dict) -> None:
    """What everyone reads before signing in is a super admin's call."""
    new = changed.get("signin_banner_text")
    if new is not None and new != current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can change the sign-in banner",
            reason="signin_banner_changed",
            user=user,
        )


def _check_password_reset(user: User, before: dict, changed: dict) -> None:
    """Password recovery by email changes how accounts are signed into, so
    only a super admin changes it. Turning it on needs email set up
    and on and PUBLIC_BASE_URL https: refused with the reason otherwise."""
    sent = system_settings.PASSWORD_RESET_SETTINGS & changed.keys()
    if any(changed[key] != before[key] for key in sent) and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can change password recovery by email",
            reason="password_reset_settings_super_admin",
            user=user,
        )
    if changed.get("password_reset_enabled") is True and before["password_reset_unavailable"]:
        raise HTTPException(status_code=422, detail=before["password_reset_unavailable"])


def _check_temporary_access(
    user: User, current: bool, changed: dict, revoke_ids: list[int] | None
) -> None:
    """Whether temporary access can be given is a super admin's call, both
    ways. The grants to revoke are only taken in the request that
    turns it off."""
    value = changed.get("temporary_access_enabled")
    if value is not None and value != current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can turn temporary access on or off",
            reason="temporary_access_changed",
            user=user,
        )
    if revoke_ids is not None and not (current and value is False):
        raise HTTPException(
            status_code=422,
            detail="Temporary access to revoke is only taken when turning temporary access off",
        )


def _revoke_on_disable(session: Session, user: User, revoke_ids: list[int]) -> None:
    """Deletes each running temporary grant named in `revoke_ids`, recording
    `access.revoked` (reason `feature_disabled`) by the super admin who turned
    temporary access off, in the request's transaction. An id that isn't a
    temporary grant, or names one that has expired, is skipped: the expiry
    job records those. The grants not named run to their end."""
    wanted = set(revoke_ids)
    if not wanted:
        return
    running = session.exec(
        select(TemporaryGrant)
        .where(TemporaryGrant.expires_at > utcnow())
        .order_by(TemporaryGrant.id)
    ).all()
    for grant in running:
        if grant.id in wanted:
            record_temporary_revoked(
                session, actor_user_id=user.id, grant=grant, reason="feature_disabled"
            )
            session.delete(grant)


def _check_alerts_enabled(user: User, current: bool, changed: dict) -> None:
    """Whether alerts run, and so call webhooks outside the installation, is
    a super admin's call, both ways."""
    value = changed.get("alerts_enabled")
    if value is not None and value != current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can turn alerts on or off",
            reason="alerts_enabled_changed",
            user=user,
        )


def _check_system_notifications(user: User, current: bool, changed: dict) -> None:
    """Whether PerchTail's own events leave for the system channels is a
    super admin's call, both ways."""
    value = changed.get("system_notifications_enabled")
    if value is not None and value != current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can turn system notifications on or off",
            reason="system_notifications_enabled_changed",
            user=user,
        )


def _switch_system_notifications(session: Session, current: bool, changed: dict) -> int | None:
    """In the request's transaction: turning system notifications off drops
    the system events' pending deliveries (alerts' stay) and returns how
    many, for the audit entry; turning them on clears when each open event
    was announced, so the next pass announces it. None otherwise."""
    from app.notifications import events
    from app.notifications.queue import drop_event_deliveries

    value = changed.get("system_notifications_enabled")
    if value is None or value == current:
        return None
    if value:
        events.reannounce_open(session)
        return None
    return drop_event_deliveries(session)


def _check_one_click_upgrade(user: User, current: bool, changed: dict) -> None:
    """Whether a super admin may upgrade the server from here is a super
    admin's call, both ways; and ONE_CLICK_UPGRADE=off on the server keeps it
    off, whatever is asked here."""
    value = changed.get("one_click_upgrade_enabled")
    if value is None or value == current:
        return
    if not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can turn the one-click upgrade on or off",
            reason="one_click_upgrade_super_admin",
            user=user,
        )
    if value and get_settings().one_click_upgrade == "off":
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Turned off by the ONE_CLICK_UPGRADE setting on the server",
                "error_code": "one_click_upgrade_locked",
            },
        )


def _switch_alerts(session: Session, current: bool, changed: dict) -> int | None:
    """In the request's transaction: turning alerts off drops the pending
    webhook calls and returns how many, for the audit entry; turning them on
    starts every alert at the current end of its files. None otherwise."""
    value = changed.get("alerts_enabled")
    if value is None or value == current:
        return None
    if value:
        alerts.resume_all(session)
        return None
    return alerts.pause_all(session)


def _check_require_mfa(user: User, current: bool, changed: dict) -> None:
    """Who must use MFA is a super admin's call, both ways."""
    value = changed.get("require_mfa_local_accounts")
    if value is not None and value != current and not user.role.is_super_admin:
        raise forbidden(
            "Only a super admin can change whether local accounts need MFA",
            reason="require_mfa_changed",
            user=user,
        )
