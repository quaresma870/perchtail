"""Login rate limiting / brute-force lockout for POST /auth/login and the
password re-confirmations that share its budget.

In-memory and per-process, not persisted to the DB or shared across
instances -- an accepted trade-off for a single-container SQLite deployment
(APScheduler is already in-process for the same reason). A restart clears
all lockouts; that's a narrow, self-healing gap, not a security regression,
since restarting the app isn't something an unauthenticated attacker can
trigger.

Two limits, both counted on failures only:

- Per account: LOGIN_MAX_ATTEMPTS failures against one username lock it for
  LOGIN_LOCKOUT_SECONDS, however many addresses the attempts come from, so
  guessing one account's password can't be spread across a botnet.
  Emergency accounts (active local super admins with MFA on,
  app/auth/mfa_policy.py) are the exception: their failures are counted per
  username *and* client address, so an anonymous caller can't lock the
  break-glass account out of every address. Their MFA is what stands against
  guessing their password from many addresses; a super admin without MFA on
  yet is counted per username like everyone else.
- Per client address (as resolved by app/request_context.py; IPv6 grouped by
  /64, since one host usually holds the whole prefix):
  LOGIN_MAX_ATTEMPTS failures from one address, across every username, lock
  that address for LOGIN_LOCKOUT_SECONDS. Other addresses keep signing in. A
  success doesn't clear it: one valid account mustn't reset the budget an
  address spends guessing others. Everyone behind one NAT or shared proxy
  shares this budget, so five failures by anyone there lock the address for
  all of them; behind a reverse proxy, TRUSTED_PROXIES must name it so each
  client is counted by its own address.

Both tables are bounded, and a flood can never evict (and so reset) a live
entry: entries only leave once they're idle -- unlocked, with no failure
inside the lockout window. When the account table is full of live entries,
a new username isn't tracked and only the address limit applies to it (it
used to refuse every new username, which let one anonymous caller lock
everybody out). When the address table is full of live entries, a new
address is refused (fail closed); filling it takes that many distinct
addresses failing inside one lockout window.

An attempt takes its place in both budgets before the password (or code) is
checked (try_reserve), under the same lock as the check that lets it through,
so attempts sent at the same time share the budget instead of each seeing
the failures recorded so far: an attempt is refused while failures plus
attempts still in progress reach LOGIN_MAX_ATTEMPTS. When the check is done
the place becomes a recorded failure or is given back (Reservation).
"""

import ipaddress
import threading
import time
from collections import deque
from dataclasses import dataclass

from app.config import get_settings

_MAX_TRACKED_ACCOUNTS = 10_000
_MAX_TRACKED_ADDRESSES = 50_000
_IPV6_PREFIX = 64
_NO_ADDRESS = "-"


@dataclass
class _AttemptState:
    failures: int = 0
    locked_until: float | None = None
    last_failure: float = 0.0
    # Attempts let through and not settled yet (try_reserve).
    in_flight: int = 0


class _Tracker:
    def __init__(self, capacity_name: str, *, refuse_when_full: bool):
        # Read through the module so tests can lower the capacity.
        self._capacity_name = capacity_name
        self._refuse_when_full = refuse_when_full
        self.state: dict[str, _AttemptState] = {}

    def _capacity(self) -> int:
        return globals()[self._capacity_name]

    @staticmethod
    def _failures_expired(entry: _AttemptState, now: float, window: float) -> bool:
        if entry.locked_until is not None:
            return entry.locked_until <= now
        return now - entry.last_failure >= window

    def _is_idle(self, entry: _AttemptState, now: float, window: float) -> bool:
        return entry.in_flight == 0 and self._failures_expired(entry, now, window)

    def _has_room(self, now: float, window: float) -> bool:
        if len(self.state) < self._capacity():
            return True
        for key in [k for k, e in self.state.items() if self._is_idle(e, now, window)]:
            del self.state[key]
        return len(self.state) < self._capacity()

    def _live(self, key: str, now: float, window: float) -> _AttemptState | None:
        """The key's entry with expired failures and lock dropped, or None
        once nothing about it is live (and then it's removed)."""
        entry = self.state.get(key)
        if entry is None:
            return None
        if self._failures_expired(entry, now, window):
            entry.failures = 0
            entry.locked_until = None
            if entry.in_flight == 0:
                del self.state[key]
                return None
        return entry

    def seconds_locked(
        self, key: str, now: float, window: float, max_attempts: int | None = None
    ) -> float | None:
        """None when the key may attempt. With `max_attempts`, attempts in
        progress count with the failures, and a key they fill waits a second
        for them to settle."""
        entry = self._live(key, now, window)
        if entry is None:
            if self._refuse_when_full and not self._has_room(now, window):
                return window
            return None
        if entry.locked_until is not None:
            return entry.locked_until - now
        if max_attempts is not None and entry.failures + entry.in_flight >= max_attempts:
            return 1.0
        return None

    def reserve(self, key: str, now: float, window: float) -> bool:
        """Counts one attempt in progress; False when the key isn't tracked
        (account table full, see the module docstring)."""
        entry = self._live(key, now, window)
        if entry is None:
            if not self._has_room(now, window):
                return False
            entry = _AttemptState()
            self.state[key] = entry
        entry.in_flight += 1
        return True

    def unreserve(self, key: str) -> None:
        entry = self.state.get(key)
        if entry is None or entry.in_flight == 0:
            return  # cleared meanwhile (reset_for_tests)
        entry.in_flight -= 1
        if entry.in_flight == 0 and entry.failures == 0 and entry.locked_until is None:
            del self.state[key]

    def record_failure(self, key: str, now: float, window: float, max_attempts: int) -> bool:
        """True when this failure is the one that locks the key."""
        entry = self._live(key, now, window)
        if entry is None:
            if not self._has_room(now, window):
                return False  # saturated: see the module docstring
            entry = _AttemptState()
            self.state[key] = entry
        entry.failures += 1
        entry.last_failure = now
        if entry.locked_until is None and entry.failures >= max_attempts:
            entry.locked_until = now + window
            return True
        return False

    def clear(self, key: str) -> None:
        """Drops the key's failures; attempts still in progress stay."""
        entry = self.state.get(key)
        if entry is None:
            return
        if entry.in_flight:
            entry.failures = 0
            entry.locked_until = None
        else:
            del self.state[key]


_lock = threading.Lock()
_accounts = _Tracker("_MAX_TRACKED_ACCOUNTS", refuse_when_full=False)
_addresses = _Tracker("_MAX_TRACKED_ADDRESSES", refuse_when_full=True)


@dataclass(frozen=True)
class FailureOutcome:
    """Which limits this failure triggered, for the audit log."""

    account_locked: bool = False
    address_locked: bool = False


def address_key(client_ip: str | None) -> str:
    """The address-limit key for a client address: the address itself, or
    its /64 for IPv6. Anything that isn't an address is used as it is."""
    if not client_ip:
        return _NO_ADDRESS
    try:
        address = ipaddress.ip_address(client_ip)
    except ValueError:
        return client_ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network(f"{address}/{_IPV6_PREFIX}", strict=False))
    return str(address)


def _account_key(username: str, client_ip: str | None, per_address: bool) -> str:
    if per_address:
        return f"{username}\x00{address_key(client_ip)}"
    return username


def _limits() -> tuple[float, int]:
    settings = get_settings()
    return float(settings.login_lockout_seconds), settings.login_max_attempts


def seconds_until_allowed(
    username: str, client_ip: str | None, *, per_address_account: bool = False
) -> float | None:
    """None if this username may attempt a login from this address;
    otherwise the seconds to wait, for a Retry-After header (the longer of
    the two limits when both apply)."""
    window, _ = _limits()
    now = time.monotonic()
    with _lock:
        waits = [
            _accounts.seconds_locked(
                _account_key(username, client_ip, per_address_account), now, window
            ),
            _addresses.seconds_locked(address_key(client_ip), now, window),
        ]
    present = [w for w in waits if w is not None]
    return max(present) if present else None


def record_failure(
    username: str, client_ip: str | None, *, per_address_account: bool = False
) -> FailureOutcome:
    window, max_attempts = _limits()
    now = time.monotonic()
    with _lock:
        account_locked = _accounts.record_failure(
            _account_key(username, client_ip, per_address_account), now, window, max_attempts
        )
        address_locked = _addresses.record_failure(
            address_key(client_ip), now, window, max_attempts
        )
    return FailureOutcome(account_locked=account_locked, address_locked=address_locked)


def record_success(
    username: str, client_ip: str | None, *, per_address_account: bool = False
) -> None:
    """Clears the account's failures. The address's stay (module docstring)."""
    with _lock:
        _accounts.clear(_account_key(username, client_ip, per_address_account))


class Reservation:
    """An attempt's place in the budgets, taken by try_reserve. Settle it
    once: failed() records the failure, succeeded() clears the account's
    failures, release() just gives the place back. Settling again is a
    no-op, so release() fits a `finally` (or `with`) after either."""

    def __init__(self, username: str, client_ip: str | None, per_address_account: bool):
        self._username = username
        self._client_ip = client_ip
        self._per_address_account = per_address_account
        self._account_key = _account_key(username, client_ip, per_address_account)
        self._address_key = address_key(client_ip)
        self._account_reserved = False
        self._settled = False

    def _unreserve(self) -> bool:
        """Gives the place back, under _lock; False when already settled."""
        if self._settled:
            return False
        self._settled = True
        if self._account_reserved:
            _accounts.unreserve(self._account_key)
        _addresses.unreserve(self._address_key)
        return True

    def failed(self) -> FailureOutcome:
        window, max_attempts = _limits()
        now = time.monotonic()
        with _lock:
            if not self._unreserve():
                return FailureOutcome()
            account_locked = _accounts.record_failure(self._account_key, now, window, max_attempts)
            address_locked = _addresses.record_failure(self._address_key, now, window, max_attempts)
        return FailureOutcome(account_locked=account_locked, address_locked=address_locked)

    def succeeded(self) -> None:
        """Clears the account's failures. The address's stay (module docstring)."""
        with _lock:
            if self._unreserve():
                _accounts.clear(self._account_key)

    def release(self) -> None:
        with _lock:
            self._unreserve()

    def __enter__(self) -> "Reservation":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


class Throttled(Exception):
    """try_reserve refused the attempt; `seconds` is for Retry-After, and
    `by_address` says the address limit refused it, whatever the username."""

    def __init__(self, seconds: float, *, by_address: bool = False):
        super().__init__(seconds)
        self.seconds = seconds
        self.by_address = by_address


def try_reserve(
    username: str, client_ip: str | None, *, per_address_account: bool = False
) -> Reservation:
    """Lets one attempt through and takes its place in both budgets, in one
    step under _lock, or raises Throttled (the longer wait of the two limits
    when both apply). Attempts in progress count like failures, so attempts
    sent at the same time can't go past LOGIN_MAX_ATTEMPTS."""
    window, max_attempts = _limits()
    now = time.monotonic()
    reservation = Reservation(username, client_ip, per_address_account)
    with _lock:
        account_wait = _accounts.seconds_locked(reservation._account_key, now, window, max_attempts)
        address_wait = _addresses.seconds_locked(
            reservation._address_key, now, window, max_attempts
        )
        present = [w for w in (account_wait, address_wait) if w is not None]
        if present:
            raise Throttled(max(present), by_address=address_wait is not None)
        reservation._account_reserved = _accounts.reserve(reservation._account_key, now, window)
        _addresses.reserve(reservation._address_key, now, window)
    return reservation


# Starting an SSO sign-in (GET /auth/sso/login) needs no account and can
# reach out to the identity provider, so every start counts, success or not:
# at most SSO_LOGINS_PER_ADDRESS per client address (address_key) in
# SSO_LOGIN_WINDOW_SECONDS. A full table refuses new addresses (fail closed).
SSO_LOGINS_PER_ADDRESS = 20
SSO_LOGIN_WINDOW_SECONDS = 60.0
_sso_logins: dict[str, deque[float]] = {}


def _trim_sso_logins(key: str, now: float) -> deque[float] | None:
    starts = _sso_logins.get(key)
    if starts is None:
        return None
    while starts and now - starts[0] >= SSO_LOGIN_WINDOW_SECONDS:
        starts.popleft()
    if not starts:
        del _sso_logins[key]
        return None
    return starts


def sso_login_from_address(client_ip: str | None) -> float | None:
    """Counts one SSO sign-in start from this address. None when it's
    allowed; otherwise the seconds to wait (and it isn't counted)."""
    key = address_key(client_ip)
    now = time.monotonic()
    with _lock:
        starts = _trim_sso_logins(key, now)
        if starts is None:
            if len(_sso_logins) >= _MAX_TRACKED_ADDRESSES:
                for other in list(_sso_logins):
                    _trim_sso_logins(other, now)
            if len(_sso_logins) >= _MAX_TRACKED_ADDRESSES:
                return SSO_LOGIN_WINDOW_SECONDS
            starts = deque()
            _sso_logins[key] = starts
        if len(starts) >= SSO_LOGINS_PER_ADDRESS:
            return max(1.0, SSO_LOGIN_WINDOW_SECONDS - (now - starts[0]))
        starts.append(now)
        return None


def reset_for_tests() -> None:
    """Test-only: clears all tracked state between test cases so one test's
    lockout can't bleed into the next."""
    with _lock:
        _accounts.state.clear()
        _addresses.state.clear()
        _sso_logins.clear()
