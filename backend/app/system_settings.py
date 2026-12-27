from sqlmodel import Session

from app.config import get_settings
from app.logging_config import get_logger
from app.models import SystemSetting

logger = get_logger(__name__)

# Missing key == this default, defined here rather than backfilled into
# every existing deployment's DB row-by-row -- see SystemSetting's
# docstring in app/models.py for why.
BOOL_DEFAULTS: dict[str, str] = {
    "audit_view_enabled": "true",
    # Whether users may switch the viewer's connections between list and
    # tree; when false, everyone sees connections_view_default only.
    "connections_view_switchable": "true",
    # The daily release check; UPDATE_CHECK=false overrides it.
    "update_check_enabled": "true",
    # Password policy (app/password_policy.py). Bandit's B105 takes a
    # "password" key for a hardcoded password; these are setting names.
    "password_reject_simple": "true",  # nosec B105
    "password_reject_personal": "true",  # nosec B105
    # The file-name index (app/name_index.py): names, sizes and times
    # of every source's rule-visible files, never content. On by default.
    "name_index_enabled": "true",
    # Whether listing a folder below a source's root is audited
    # (`source.browse`); opening a source, its root, always is. On by default.
    "audit_folder_listings": "true",
    # Redaction (app/redaction_rules.py), for super admins only
    # (REDACTION_SETTINGS). Off by default; on with no enabled rule, nothing
    # changes. When on, it applies to everyone, super admins included.
    "redaction_enabled": "false",
    # Whether downloads (single files, folder ZIPs, archives and their
    # members) are redacted too while redaction is on; off, they carry the
    # original content and only the viewer, Tail and alerts are redacted.
    "redaction_downloads": "true",
    # Whether a redacted download's file name says so (`app.redacted.log`);
    # only counts while downloads are redacted.
    "redaction_download_suffix": "true",
    # MFA for every local account, not only the administrators who always
    # need it (app/auth/mfa_policy.py). On by default for new installs; an
    # install from before this default keeps off (migration b4d8e2f61a93
    # stores it there). Super admins only.
    "require_mfa_local_accounts": "true",
    # Password recovery by email for local accounts (
    # app/auth/password_reset.py). Off by default; super admins only
    # (PASSWORD_RESET_SETTINGS). Only works while email is set up and on and
    # PUBLIC_BASE_URL is https.
    "password_reset_enabled": "false",
    # Temporary access (app/api/temporary_access.py). Off by default on
    # every install; super admins only. Off, no new temporary access is
    # given; turning it off revokes the running ones the super admin picks
    # (app/api/system_settings.py, `revoke_temporary_grant_ids`), and the
    # others run to their end.
    "temporary_access_enabled": "false",
    # Live alerts (app/alerts.py) as a whole. Off by default on new
    # installs, so none calls a webhook until a super admin turns them on; an
    # install from before this default keeps them on (the migration after
    # d3b9f5a17c42 stores it there). Super admins only. Off, alerts are kept
    # but paused: no pass reads or sends anything, and turning them off drops
    # the pending webhook calls (app/api/system_settings.py).
    "alerts_enabled": "false",
    # PerchTail's own events told to system channels
    # (app/notifications/events.py), apart from alerts_enabled. Off by
    # default on every install, upgraded ones too; super admins only. Off,
    # the events are still followed but nothing is queued or sent, and
    # turning it off drops their pending deliveries
    # (app/api/system_settings.py).
    "system_notifications_enabled": "false",
    # The one-click server upgrade (app/upgrade.py): off by default, super
    # admins only, and locked off while ONE_CLICK_UPGRADE=off whatever is
    # stored here. Not part of the YAML export.
    "one_click_upgrade_enabled": "false",
}

# The password recovery settings, which only a super admin may change
# (app/api/system_settings.py).
PASSWORD_RESET_SETTINGS: frozenset[str] = frozenset(
    {"password_reset_enabled", "password_reset_minutes"}
)

# The redaction settings, which only a super admin may change (app/api/system_settings.py).
REDACTION_SETTINGS: frozenset[str] = frozenset(
    {"redaction_enabled", "redaction_downloads", "redaction_download_suffix"}
)

# Enumerated string settings: key -> (default, allowed values). A value
# outside the allowed set is never stored (the API validates with a
# Literal, set_choice re-checks).
CHOICE_DEFAULTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "connections_view_default": ("list", ("list", "tree")),
    # How the explorer orders a folder by default; each user can pick
    # their own (app/preferences.py).
    "explorer_sort_default": (
        "name_asc",
        ("name_asc", "name_desc", "mtime_desc", "mtime_asc", "size_desc"),
    ),
    # Upgrading push agents from the portal (app/agent_upgrade_policy.py),
    # Settings -> Agents. Off by default: it replaces a binary on every host
    # that runs an agent. Each host can still refuse with
    # PERCHTAIL_REMOTE_UPGRADE=false.
    "agent_upgrade_policy": ("off", ("off", "manual", "automatic")),
    # What a sign-in does once its user already has session_max_per_user
    # sessions (app/auth/sessions.py, make_room_for_session): end the ones
    # used longest ago, or refuse the sign-in.
    "session_limit_action": ("end_oldest", ("end_oldest", "refuse")),
}

# Separate from BOOL_DEFAULTS since get_all_bool()/get_bool() would silently
# misread a non-bool value (int("365") == "true" is just always False, no
# error to catch the mistake) -- keeping the two dicts distinct by type
# makes that a KeyError instead of a wrong answer.
INT_DEFAULTS: dict[str, str] = {
    # Admin-configurable from Settings -> Audit log (see app/audit_purge.py's
    # scheduled sweep), not just an env var -- this was an explicit open
    # decision ("audit log retention -- keep forever, or expire after N
    # months?"), resolved as: admin picks a number, default
    # 365. 0 means "keep forever" (the purge sweep no-ops).
    "audit_retention_days": "365",
    # How many folders one source may read: 1 turns the feature off.
    # Never above source_roots.HARD_MAX_ROOTS, whatever is stored.
    "source_max_roots": "20",
    # Password policy (app/password_policy.py): NIST SP 800-63B
    # defaults, so history, character classes and expiry start off (0).
    # Setting names, not passwords (Bandit B105, as above).
    "password_min_length": "12",  # nosec B105
    "password_max_length": "128",  # nosec B105
    "password_history": "0",  # nosec B105
    "password_required_classes": "0",  # nosec B105
    "password_max_age_days": "0",  # nosec B105
    # How often the explorer re-lists the folders a user has open, in
    # seconds; 0 turns it off. Only the listing, never file content.
    "explorer_refresh_seconds": "30",
    # How often Tail checks an open file for new lines, in
    # seconds: one of TAIL_INTERVALS_SECONDS.
    "tail_interval_seconds": "2",
    # Background check of every source's reachability, in minutes;
    # 0 turns it off. One connection per source per interval.
    "source_check_minutes": "10",
    # How old a source's file-name index may get, in minutes: each
    # source is listed again once its index is older than this.
    "name_index_minutes": "30",
    # Live alerts (app/alerts.py): how often a pass reads what was
    # appended to the files alerts watch.
    "alerts_interval_seconds": "60",
    # Credentials older than this are flagged in the Sources list;
    # 0 turns the warning off.
    "credential_max_age_days": "90",
    # Server-side limits on connector work (app/limits.py): listings,
    # opens, downloads, folder ZIPs and archive listings running at once in
    # all, and on one source; downloads and folder ZIPs one user may have in
    # progress. Over a limit, the request is answered 503 with Retry-After.
    "concurrency_global": "32",
    "concurrency_per_source": "8",
    "concurrency_user_transfers": "2",
    # The most entries a folder or archive listing returns; the
    # explorer says when there were more.
    "listing_max_entries": "5000",
    # Files bigger than this, in MB, open at their end in the viewer (the
    # last MiB, read through /follow) instead of being copied whole first;
    # 0 opens every file whole.
    "open_from_end_mb": "50",
    # Automatic agent upgrades (app/agent_upgrade_policy.py): the
    # window's days (a bit per day, Monday first: 127 is every day), start
    # (minutes after midnight, server time) and length in hours; how many
    # consecutive failures suspend a source's automatic upgrades; and how
    # many agents upgrade at once.
    "agent_upgrade_window_days": "127",
    "agent_upgrade_window_start_minutes": "120",
    "agent_upgrade_window_hours": "4",
    "agent_upgrade_failure_limit": "3",
    "agent_upgrade_concurrency": "5",
    # Scheduled online backup (app/backup.py), in hours, 1 to 168;
    # 0 turns it off. Every 24 hours on a new install; an install from before
    # this default keeps its own value (migration f7a2c4e9b351 stores 0 there).
    "backup_interval_hours": "24",
    # How long a password-reset link works, in minutes, 5 to 60.
    "password_reset_minutes": "30",
    # A session unused for this long, in minutes, ends (app/auth/sessions.py);
    # 0 turns it off, otherwise 5 to 720.
    "session_idle_minutes": "60",
    # The longest temporary access an admin may give (
    # app/api/temporary_access.py), in hours, 1 to 2160. Lowering it doesn't
    # shorten temporary access already given.
    "temporary_access_max_hours": "168",
    # The most sessions one user may have at once (app/auth/sessions.py),
    # 0 to 100; 0, the default on every install, is no limit. Lowering it
    # doesn't end sessions already open.
    "session_max_per_user": "0",
}

# Inclusive (minimum, maximum) of the integer settings whose stored value is
# clamped on every read (get_int). The API validates against the same bounds
# (app/api/system_settings.py), so a value outside them is never stored again,
# but one stored by an older release, or written directly, is read within them.
# One process saturates before the connector limits could use more, and
# listing every source more often than every 15 minutes adds load and no use.
INT_BOUNDS: dict[str, tuple[int, int]] = {
    "concurrency_global": (1, 32),
    "concurrency_per_source": (1, 16),
    "concurrency_user_transfers": (1, 8),
    "name_index_minutes": (15, 1440),
    "session_max_per_user": (0, 100),
}

# How long a session lasts from its sign-in, in hours (app/auth/sessions.py).
# Not in INT_DEFAULTS: with no stored value it is SESSION_TTL_HOURS, read
# through get_session_lifetime; once stored, the stored value. Read within
# these bounds, whichever it comes from.
SESSION_LIFETIME_KEY = "session_lifetime_hours"
SESSION_LIFETIME_BOUNDS: tuple[int, int] = (1, 720)

# Free text, stored as given once checked (app/api/system_settings.py). A
# missing key is the default here.
TEXT_DEFAULTS: dict[str, str] = {
    # Shown on the sign-in page above the form, as plain text; empty is no
    # banner. Super admins only.
    "signin_banner_text": "",
}

# Keys already warned about in this process: the warning is logged once each.
_clamp_warned: set[str] = set()

# Lists of words, stored one per line. A missing key is an empty list.
LIST_DEFAULTS: dict[str, tuple[str, ...]] = {
    # Words no password may contain (app/password_policy.py), besides
    # "perchtail": the organization's name, for example.
    "password_context_words": (),
}


def get_bool(session: Session, key: str) -> bool:
    row = session.get(SystemSetting, key)
    raw = row.value if row is not None else BOOL_DEFAULTS[key]
    return raw == "true"


def get_all_bool(session: Session) -> dict[str, bool]:
    return {key: get_bool(session, key) for key in BOOL_DEFAULTS}


def set_bool(session: Session, key: str, value: bool) -> None:
    if key not in BOOL_DEFAULTS:
        raise KeyError(key)
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value="true" if value else "false"))
    else:
        row.value = "true" if value else "false"


def get_int(session: Session, key: str) -> int:
    row = session.get(SystemSetting, key)
    raw = row.value if row is not None else INT_DEFAULTS[key]
    value = int(raw)
    bounds = INT_BOUNDS.get(key)
    if bounds is None:
        return value
    used = max(bounds[0], min(value, bounds[1]))
    if used != value and key not in _clamp_warned:
        _clamp_warned.add(key)
        logger.warning("system_settings.value_clamped", key=key, stored=value, used=used)
    return used


def set_int(session: Session, key: str, value: int) -> None:
    if key not in INT_DEFAULTS:
        raise KeyError(key)
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=str(value)))
    else:
        row.value = str(value)


def get_list(session: Session, key: str) -> list[str]:
    row = session.get(SystemSetting, key)
    if row is None:
        return list(LIST_DEFAULTS[key])
    # set_list joins with "\n" only: splitlines() would also split on
    # \r, \x0b, \x85 and the like inside a value.
    return [line for line in row.value.split("\n") if line]


def set_list(session: Session, key: str, values: list[str]) -> None:
    if key not in LIST_DEFAULTS:
        raise KeyError(key)
    value = "\n".join(values)
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value


def get_text(session: Session, key: str) -> str:
    row = session.get(SystemSetting, key)
    return row.value if row is not None else TEXT_DEFAULTS[key]


def set_text(session: Session, key: str, value: str) -> None:
    if key not in TEXT_DEFAULTS:
        raise KeyError(key)
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value


def get_session_lifetime(session: Session) -> tuple[int, str]:
    """The session lifetime in hours and where it comes from: `setting` when
    one is stored, `environment` (SESSION_TTL_HOURS) otherwise. Within
    SESSION_LIFETIME_BOUNDS either way."""
    row = session.get(SystemSetting, SESSION_LIFETIME_KEY)
    if row is None:
        value, source = get_settings().session_ttl_hours, "environment"
    else:
        value, source = int(row.value), "setting"
    low, high = SESSION_LIFETIME_BOUNDS
    used = max(low, min(value, high))
    if used != value and SESSION_LIFETIME_KEY not in _clamp_warned:
        _clamp_warned.add(SESSION_LIFETIME_KEY)
        logger.warning(
            "system_settings.value_clamped",
            key=SESSION_LIFETIME_KEY,
            stored=value,
            used=used,
            source=source,
        )
    return used, source


def set_session_lifetime(session: Session, hours: int) -> None:
    row = session.get(SystemSetting, SESSION_LIFETIME_KEY)
    if row is None:
        session.add(SystemSetting(key=SESSION_LIFETIME_KEY, value=str(hours)))
    else:
        row.value = str(hours)


def get_choice(session: Session, key: str) -> str:
    default, allowed = CHOICE_DEFAULTS[key]
    row = session.get(SystemSetting, key)
    value = row.value if row is not None else default
    return value if value in allowed else default


def set_choice(session: Session, key: str, value: str) -> None:
    _default, allowed = CHOICE_DEFAULTS[key]
    if value not in allowed:
        raise ValueError(f"{key} must be one of {allowed}")
    row = session.get(SystemSetting, key)
    if row is None:
        session.add(SystemSetting(key=key, value=value))
    else:
        row.value = value
