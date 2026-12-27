"""OIDC SSO — the second `AuthProvider` behind the abstracted
provider interface, alongside `LocalPasswordProvider`. Unlike password auth
this is a multi-step, redirect-based flow, so it doesn't fit a single
`authenticate()` call — `OIDCProvider` instead exposes the two steps the
login/callback endpoints need.

JWKS parsing and ID-token signature verification go through `joserfc`
(authlib's own `authlib.jose` is deprecated in favor of it as of authlib
1.7). The authorization-code exchange itself is just a couple of HTTP calls,
kept as small, individually-mockable module-level functions rather than
routed through authlib's OAuth2Client, so tests can monkeypatch each step
directly instead of faking that client's internals — the same "mock the
client, don't hit a real remote" convention the SSH/SMB/WinRM connector
tests already use (see CONTRIBUTING.md)."""

import base64
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import InvalidToken
from joserfc import jwt
from joserfc.jwk import KeySet
from sqlmodel import Session, select

from app import profile
from app.audit import record_audit_event
from app.auth.models import (
    AuthProviderType,
    MembershipSource,
    Role,
    SSOGroupRoleMapping,
    User,
    UserGroup,
    UserGroupMember,
)
from app.auth.rbac import is_last_active_super_admin
from app.config import get_settings
from app.crypto import decrypt_secret, encrypt_secret
from app.logging_config import get_logger
from app.timeutils import utcnow
from app.webhook_safety import resolve_pinned_webhook_target

logger = get_logger(__name__)

STATE_TTL_SECONDS = 600
HTTP_TIMEOUT_SECONDS = 10
# The discovery document's endpoints PerchTail calls or sends browsers to.
DISCOVERY_ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class InsecureIdPURLError(ValueError):
    """An issuer or IdP endpoint that isn't https://. The message names which
    one and says what's accepted; it never quotes a secret."""


def require_https(url: object, what: str) -> None:
    """Refuses anything but an https:// URL with a host, so the ID token, the
    client secret and the authorization code never travel in clear text.
    SSO_ALLOW_HTTP_LOCALHOST=true also accepts http:// on a loopback host,
    for local development only."""
    if not isinstance(url, str):
        raise InsecureIdPURLError(f"The {what} is missing")
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host:
        return
    if (
        parts.scheme == "http"
        and host in _LOOPBACK_HOSTS
        and get_settings().sso_allow_http_localhost
    ):
        return
    raise InsecureIdPURLError(f"The {what} must be an https:// URL")


class IssuerMismatchError(ValueError):
    """The discovery document names an issuer other than the configured one.
    The message quotes neither of them."""


def _same_issuer(configured: str, discovered: object) -> bool:
    """Exact comparison, ignoring only a trailing slash (OpenID Connect
    Discovery 1.0, section 4.3)."""
    return isinstance(discovered, str) and discovered.rstrip("/") == configured.rstrip("/")


@dataclass
class OIDCSettings:
    issuer: str
    client_id: str
    client_secret: str
    scopes: str = "openid email profile"
    # Name of the ID token claim carrying the user's IdP group memberships
    # (e.g. "groups", or "roles" for some IdPs) -- see
    # resolve_group_mapped_role_id. None/empty disables group-to-role
    # auto-mapping entirely, same as today's behavior.
    group_claim: str | None = None


def read_provider_config(ciphertext: str) -> dict | None:
    """The provider's decrypted settings, or None when they can't be
    decrypted with the current CREDENTIAL_ENCRYPTION_KEY and salt (the key
    or the salt was lost or changed outside `app.rotate_credential_key`).
    Callers treat None as "the stored secret is unreadable": the admin page
    still lists the provider so a new secret can be saved, and a login fails
    with the usual neutral error."""
    try:
        return json.loads(decrypt_secret(ciphertext))
    except InvalidToken:
        return None


def parse_oidc_settings(raw_config: dict) -> OIDCSettings:
    return OIDCSettings(
        issuer=raw_config["issuer"],
        client_id=raw_config["client_id"],
        client_secret=raw_config["client_secret"],
        scopes=raw_config.get("scopes", "openid email profile"),
        group_claim=raw_config.get("group_claim") or None,
    )


def extract_claim_groups(claims: dict, group_claim: str | None) -> list[str]:
    """Reads the configured group claim out of the ID token's claims and
    normalizes it to a list of group names -- IdPs vary on whether a
    single-group claim comes back as a bare string or a one-element list."""
    if not group_claim:
        return []
    value = claims.get(group_claim)
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value]
    return []


def resolve_group_mapping(session: Session, claim_groups: list[str]) -> SSOGroupRoleMapping | None:
    """The SSOGroupRoleMapping the user's IdP groups match, or None if none
    does. Mappings are evaluated in `order`, last match wins, same semantics
    as Rule's include/exclude precedence."""
    if not claim_groups:
        return None
    claim_set = set(claim_groups)
    mappings = session.exec(select(SSOGroupRoleMapping).order_by(SSOGroupRoleMapping.order)).all()
    matched: SSOGroupRoleMapping | None = None
    for mapping in mappings:
        if mapping.group_name in claim_set:
            matched = mapping
    return matched


def resolve_group_mapped_role_id(session: Session, claim_groups: list[str]) -> int | None:
    """Returns the role_id the user's IdP groups map to, or None if none of
    the configured SSOGroupRoleMapping rows match -- callers decide what
    "no match" means (fall back to the no-access default for a brand-new
    user; leave the existing role untouched for a returning one). See
    `resolve_group_mapping`."""
    mapping = resolve_group_mapping(session, claim_groups)
    return mapping.role_id if mapping is not None else None


def sync_idp_groups(session: Session, user: User, claim_groups: list[str]) -> None:
    """Brings the user's SSO-added group memberships in line with this
    sign-in's group claim, without committing (the sign-in commits it with
    the rest). For each group whose `idp_group` the claim names (compared
    exactly, as `resolve_group_mapping` compares), the user becomes a member
    with `source` `idp`, unless they are a member already (a `manual`
    membership stays `manual`). Each `idp` membership whose group no longer
    names a group in the claim (it left the claim, or the group's `idp_group`
    was changed or cleared) is removed. `manual` memberships are never
    touched. Each change is audited as group_member.add or
    group_member.remove with `via: sso` and the group's `idp_group`, never
    the claim itself."""
    claim_set = set(claim_groups)
    matched: list[UserGroup] = []
    if claim_set:
        matched = list(
            session.exec(
                select(UserGroup)
                .where(UserGroup.idp_group.is_not(None), UserGroup.idp_group.in_(sorted(claim_set)))
                .order_by(UserGroup.id)
            ).all()
        )
    memberships = {
        membership.group_id: membership
        for membership in session.exec(
            select(UserGroupMember).where(UserGroupMember.user_id == user.id)
        ).all()
    }

    for group in matched:
        if group.id in memberships:
            continue
        session.add(
            UserGroupMember(group_id=group.id, user_id=user.id, source=MembershipSource.idp)
        )
        _record_sso_membership(session, user, "group_member.add", group.id, group.idp_group)

    kept = {group.id for group in matched}
    for group_id, membership in sorted(memberships.items()):
        if membership.source != MembershipSource.idp or group_id in kept:
            continue
        group = session.get(UserGroup, group_id)
        session.delete(membership)
        _record_sso_membership(
            session, user, "group_member.remove", group_id, group.idp_group if group else None
        )


def _record_sso_membership(
    session: Session, user: User, action: str, group_id: int, idp_group: str | None
) -> None:
    """Audits one membership a sign-in added or removed (`sync_idp_groups`),
    recorded by the signed-in user, with `via: sso` and the group's
    `idp_group`, never the claim itself."""
    record_audit_event(
        session,
        user_id=user.id,
        action=action,
        target_type="user",
        target_id=user.id,
        metadata={
            "group_id": group_id,
            "user_id": user.id,
            "via": "sso",
            "idp_group": idp_group,
        },
    )


def _idp_request(method: str, url: str, what: str, **kwargs) -> httpx.Response:
    """One request to the identity provider (discovery, JWKS, token), under
    the same address policy as alert webhooks (app/webhook_safety.py): the
    host must resolve only to global addresses, the connection goes to the
    address that was checked (no second lookup, so no DNS rebinding), with
    the real host name kept for the Host header and certificate checks, and
    redirects aren't followed. SSO_ALLOW_HTTP_LOCALHOST=true lets through a
    loopback host as well, for local development, and nothing else.

    Raises InsecureIdPURLError for a URL that isn't https://,
    UnsafeWebhookURLError for a refused address, and httpx's errors (a 3xx
    included) for the rest. The messages can name the host: they go to the
    log, never to the caller."""
    require_https(url, what)
    host = (urlsplit(url.strip()).hostname or "").lower()
    if host in _LOOPBACK_HOSTS and get_settings().sso_allow_http_localhost:
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = client.request(method, url, **kwargs)
    else:
        target = resolve_pinned_webhook_target(url)
        with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = client.request(
                method,
                target.url,
                headers={"Host": target.host_header},
                extensions={"sni_hostname": target.sni_hostname},
                **kwargs,
            )
    response.raise_for_status()
    return response


def fetch_discovery_document(issuer: str) -> dict:
    """GET <issuer>/.well-known/openid-configuration (see _idp_request for
    the address policy). Raises on any HTTP or network failure — callers
    log it and answer neutrally —, InsecureIdPURLError when the issuer or
    any endpoint the document names (DISCOVERY_ENDPOINTS) isn't https://,
    and IssuerMismatchError when the document's `issuer` isn't the
    configured one: its endpoints and keys then speak for another identity
    provider."""
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    response = _idp_request("GET", url, "issuer URL")
    document = response.json()
    if not isinstance(document, dict):
        raise ValueError("The discovery document isn't a JSON object")
    if not _same_issuer(issuer, document.get("issuer")):
        raise IssuerMismatchError(
            "The identity provider's discovery document names a different issuer"
        )
    for name in DISCOVERY_ENDPOINTS:
        if name in document:
            require_https(document[name], f"identity provider's {name}")
    return document


# Discovery documents of the sign-ins started lately, by issuer, so an
# anonymous caller hitting /auth/sso/login can't make each request wait on
# the identity provider. Cleared whenever an SSO provider is saved.
DISCOVERY_CACHE_SECONDS = 600.0
_discovery_cache: dict[str, tuple[float, dict]] = {}
_discovery_cache_lock = threading.Lock()


def cached_discovery_document(issuer: str) -> dict:
    """fetch_discovery_document, reusing a document fetched for the same
    issuer in the last DISCOVERY_CACHE_SECONDS. Only a document that passed
    every check is kept; a failure is never cached."""
    now = time.monotonic()
    with _discovery_cache_lock:
        cached = _discovery_cache.get(issuer)
        if cached is not None and now - cached[0] < DISCOVERY_CACHE_SECONDS:
            return cached[1]
    document = fetch_discovery_document(issuer)
    with _discovery_cache_lock:
        _discovery_cache[issuer] = (time.monotonic(), document)
    return document


def clear_discovery_cache() -> None:
    with _discovery_cache_lock:
        _discovery_cache.clear()


def fetch_jwks(jwks_uri: str) -> dict:
    return _idp_request("GET", jwks_uri, "identity provider's jwks_uri").json()


def generate_code_verifier() -> str:
    """A PKCE code verifier (RFC 7636): 64 random bytes, 86 URL-safe
    characters, inside the 43 to 128 the RFC allows."""
    return secrets.token_urlsafe(64)


def code_challenge_s256(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def exchange_code_for_tokens(
    *,
    token_endpoint: str,
    code: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
    code_verifier: str,
) -> dict:
    response = _idp_request(
        "POST",
        token_endpoint,
        "identity provider's token_endpoint",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": code_verifier,
        },
    )
    return response.json()


# Signature algorithms an ID token may use: asymmetric only, so neither
# `none` nor an HMAC keyed with something the client knows (HS*) is ever
# accepted, whatever the token's header says.
ASYMMETRIC_ID_TOKEN_ALGORITHMS = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES384",
        "ES512",
        "EdDSA",
        "Ed25519",
    }
)
# OpenID Connect Discovery's default when the provider announces nothing.
DEFAULT_ID_TOKEN_ALGORITHMS = ("RS256",)


def id_token_algorithms(discovery: dict) -> list[str]:
    """The algorithms accepted for this provider's ID tokens: the asymmetric
    ones its discovery document announces (id_token_signing_alg_values_
    supported), or RS256 when it announces none. A provider announcing only
    `none` or HS* gets an empty list, so its tokens are all refused."""
    announced = discovery.get("id_token_signing_alg_values_supported")
    if not isinstance(announced, list) or not announced:
        return list(DEFAULT_ID_TOKEN_ALGORITHMS)
    return [alg for alg in announced if alg in ASYMMETRIC_ID_TOKEN_ALGORITHMS]


def verify_id_token(
    id_token: str,
    *,
    jwks: dict,
    issuer: str,
    client_id: str,
    nonce: str,
    algorithms: list[str] | tuple[str, ...] = DEFAULT_ID_TOKEN_ALGORITHMS,
) -> dict:
    """Validates the ID token's signature against the IdP's published JWKS,
    with one of `algorithms` (never `none` or HS*), and its iss/exp/iat/aud/
    azp/nonce claims; exp and iat must be present. Raises `ValueError` on
    any failure of the claims (joserfc's own errors for the signature) — an
    ID token's claims are never trusted without this."""
    allowed = [alg for alg in algorithms if alg in ASYMMETRIC_ID_TOKEN_ALGORITHMS]
    if not allowed:
        raise ValueError("the identity provider announces no accepted signing algorithm")
    key_set = KeySet.import_key_set(jwks)
    token = jwt.decode(id_token, key_set, algorithms=allowed)

    claims_registry = jwt.JWTClaimsRegistry(
        iss={"essential": True, "value": issuer},
        exp={"essential": True},
        iat={"essential": True},
    )
    try:
        claims_registry.validate(token.claims)
    except Exception as exc:  # noqa: BLE001 - re-raised as a uniform ValueError for callers
        raise ValueError(f"invalid ID token claims: {exc}") from exc

    aud = token.claims.get("aud")
    allowed_aud = aud if isinstance(aud, list) else [aud]
    if client_id not in allowed_aud:
        raise ValueError("unexpected audience in ID token")
    # With several audiences, the party the token was issued to must be
    # this client (OpenID Connect Core 1.0, 3.1.3.7).
    if len(allowed_aud) > 1 and token.claims.get("azp") != client_id:
        raise ValueError("unexpected authorized party in ID token")

    if token.claims.get("nonce") != nonce:
        raise ValueError("nonce mismatch")

    return token.claims


def build_authorization_url(
    *,
    authorization_endpoint: str,
    client_id: str,
    redirect_uri: str,
    scopes: str,
    state: str,
    nonce: str,
    code_challenge: str,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{authorization_endpoint}?{urlencode(params)}"


def encode_state(nonce: str, code_verifier: str) -> str:
    """Self-contained, encrypted state param (Fernet, via app.crypto) instead
    of a server-side state table — Fernet tokens already embed a creation
    timestamp, which `decode_state` uses for expiry. Carries the nonce and
    the PKCE code verifier, which never reaches the browser in clear."""
    return encrypt_secret(json.dumps({"nonce": nonce, "code_verifier": code_verifier}))


def decode_state(state: str) -> tuple[str, str]:
    """Returns (nonce, code_verifier), or raises if `state` is malformed,
    tampered with, or older than STATE_TTL_SECONDS."""
    payload = json.loads(decrypt_secret(state, ttl=STATE_TTL_SECONDS))
    nonce, code_verifier = payload["nonce"], payload["code_verifier"]
    if not isinstance(nonce, str) or not isinstance(code_verifier, str):
        raise ValueError("malformed state")
    return nonce, code_verifier


# SSO states already used, in memory and per process like the rest of the SSO
# sign-in state (app/login_throttle.py): the SHA-256 of the state's nonce (never
# the value) -> when it stops being valid. Keyed by what a state carries, not by
# its text: the same state can be written in more than one way (base64 decoding
# skips characters outside its alphabet). A state is also refused once it is
# older than STATE_TTL_SECONDS, so an entry only has to outlive that.
MAX_CONSUMED_STATES = 50_000
_consumed_states: dict[str, float] = {}
_consumed_lock = threading.Lock()


def _clock() -> float:
    return time.monotonic()


def consume_state(nonce: str) -> bool:
    """Marks the state carrying `nonce` (decode_state) as used. True the first
    time, False if it was used before, or if the register is full of states
    still valid (fails closed rather than forgetting one). Starts of SSO are
    limited per address, so the limit isn't reached in normal use."""
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    now = _clock()
    with _consumed_lock:
        if digest in _consumed_states and _consumed_states[digest] > now:
            return False
        for key in [k for k, expires in _consumed_states.items() if expires <= now]:
            del _consumed_states[key]
        if len(_consumed_states) >= MAX_CONSUMED_STATES:
            return False
        _consumed_states[digest] = now + STATE_TTL_SECONDS
        return True


def reset_consumed_states() -> None:
    """Test-only: forgets the states already used."""
    with _consumed_lock:
        _consumed_states.clear()


def email_is_verified(claims: dict) -> bool:
    """Whether the ID token says its `email` is verified: `email_verified`
    true (some IdPs send it as the string "true"). Missing means no."""
    verified = claims.get("email_verified")
    if isinstance(verified, str):
        return verified.strip().lower() == "true"
    return verified is True


def find_or_provision_user(
    session: Session,
    *,
    issuer: str,
    external_id: str,
    email: str,
    no_access_role_id: int,
    mapped_role_id: int | None = None,
) -> User:
    """Finds the existing SSO user by (auth_provider=oidc, issuer,
    external_id) -- `sub` is only unique per issuer, so a user from one IdP
    can never be matched to an account another IdP created -- or
    auto-provisions a new one --
    `mapped_role_id` (see resolve_group_mapped_role_id) if the IdP's group
    claim matched a configured SSOGroupRoleMapping, else the no-access
    default role. Does not attempt to link to an existing local account
    sharing the same email/username — that's a deliberate account-linking
    decision left out of v1. A username collision makes the insert fail;
    api/auth.py's callback handler rolls back, audits it as a failed SSO
    login and sends the browser back to the login page with the neutral SSO
    error."""
    user = session.exec(
        select(User).where(
            User.auth_provider == AuthProviderType.oidc,
            User.external_issuer == issuer,
            User.external_id == external_id,
        )
    ).first()
    if user is not None:
        return user

    user = User(
        username=email,
        password_hash=None,
        role_id=mapped_role_id if mapped_role_id is not None else no_access_role_id,
        auth_provider=AuthProviderType.oidc,
        external_issuer=issuer,
        external_id=external_id,
    )
    session.add(user)
    session.flush()

    record_audit_event(
        session,
        user_id=user.id,
        action="user.sso_provision",
        target_type="user",
        target_id=user.id,
        metadata={"username": email, "issuer": issuer, "external_id": external_id},
    )
    session.commit()
    session.refresh(user)
    return user


class OIDCProvider:
    def __init__(self, settings: OIDCSettings):
        self.settings = settings

    def authorization_redirect_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_verifier: str
    ) -> str:
        # Cached: this is the step an anonymous caller can start at will.
        discovery = cached_discovery_document(self.settings.issuer)
        authorization_endpoint = discovery["authorization_endpoint"]
        require_https(authorization_endpoint, "identity provider's authorization_endpoint")
        return build_authorization_url(
            authorization_endpoint=authorization_endpoint,
            client_id=self.settings.client_id,
            redirect_uri=redirect_uri,
            scopes=self.settings.scopes,
            state=state,
            nonce=nonce,
            code_challenge=code_challenge_s256(code_verifier),
        )

    def complete_login(
        self,
        session: Session,
        *,
        code: str,
        redirect_uri: str,
        nonce: str,
        code_verifier: str,
        no_access_role_id: int,
    ) -> User:
        """Exchanges the authorization code, verifies the ID token, and
        returns the signed-in (or freshly-provisioned) user with its
        last_login_at/audit trail updated and committed. Raises `ValueError`
        for any failure the caller should treat as "login didn't succeed"
        (bad/expired code, invalid token, deactivated account) — distinct
        from httpx's own exceptions, which mean the IdP itself was
        unreachable."""
        discovery = fetch_discovery_document(self.settings.issuer)
        tokens = exchange_code_for_tokens(
            token_endpoint=discovery["token_endpoint"],
            code=code,
            redirect_uri=redirect_uri,
            client_id=self.settings.client_id,
            client_secret=self.settings.client_secret,
            code_verifier=code_verifier,
        )
        id_token = tokens.get("id_token")
        if not id_token:
            raise ValueError("IdP response did not include an id_token")

        jwks = fetch_jwks(discovery["jwks_uri"])
        claims = verify_id_token(
            id_token,
            jwks=jwks,
            issuer=self.settings.issuer,
            client_id=self.settings.client_id,
            nonce=nonce,
            algorithms=id_token_algorithms(discovery),
        )

        external_id = claims.get("sub")
        if not external_id:
            raise ValueError("ID token is missing a sub claim")
        email = claims.get("email") if email_is_verified(claims) else None
        email = email or claims.get("preferred_username") or external_id

        claim_groups = extract_claim_groups(claims, self.settings.group_claim)
        mapping = resolve_group_mapping(session, claim_groups)
        mapped_role_id = mapping.role_id if mapping is not None else None

        user = find_or_provision_user(
            session,
            # verify_id_token already checked `iss` equals the configured
            # issuer; the claim is what identifies the IdP that vouched.
            issuer=claims["iss"],
            external_id=external_id,
            email=email,
            no_access_role_id=no_access_role_id,
            mapped_role_id=mapped_role_id,
        )
        if not user.active:
            raise ValueError("account is deactivated")

        # Name and email follow the IdP: read-only in My profile.
        profile.sync_from_claims(session, user, claims)

        # Re-synced on every login, not just first provisioning -- see
        # SSOGroupRoleMapping's docstring for why this can override a
        # manual role change made directly in PerchTail. With no matching
        # mapping the account drops to the no-access role: leaving the IdP
        # group takes away what the group gave.
        target_role_id = mapped_role_id if mapped_role_id is not None else no_access_role_id
        if user.role_id != target_role_id:
            self._sync_role(session, user, target_role_id, claim_groups, matched=mapping)
        # The group that gave the role, for the access report: only that
        # one name, never the token's other groups. With no match the role
        # wasn't set by a mapping at this sign-in, so nothing is recorded;
        # nor when the role was kept against the mapping (the last active
        # super admin), since that group didn't give it.
        user.sso_role_group = (
            mapping.group_name if mapping is not None and user.role_id == mapping.role_id else None
        )
        # Then the groups the IdP fills (UserGroup.idp_group), in the same
        # transaction: the union of role and groups is what the user holds.
        sync_idp_groups(session, user, claim_groups)

        user.last_login_at = utcnow()
        session.add(user)
        record_audit_event(
            session,
            user_id=user.id,
            action="user.login",
            target_type="user",
            target_id=user.id,
            metadata={"via": "oidc"},
        )
        session.commit()
        session.refresh(user)
        return user

    @staticmethod
    def _sync_role(
        session: Session,
        user: User,
        role_id: int,
        claim_groups: list[str],
        *,
        matched: SSOGroupRoleMapping | None,
    ) -> None:
        """Gives the user the role this sign-in's groups call for, audited
        as user.sso_role_synced. The last active super admin is never
        demoted this way: the role is kept and a warning is logged, so a
        change at the IdP can't leave the installation without one."""
        new_role = session.get(Role, role_id)
        if (
            user.role.is_super_admin
            and (new_role is None or not new_role.is_super_admin)
            and is_last_active_super_admin(session, user)
        ):
            logger.warning(
                "sso.role_sync_kept_last_super_admin",
                user_id=user.id,
                role_id=role_id,
                matched_mapping=matched is not None,
            )
            return
        user.role_id = role_id
        record_audit_event(
            session,
            user_id=user.id,
            action="user.sso_role_synced",
            target_type="user",
            target_id=user.id,
            metadata={
                "role_id": role_id,
                "groups": claim_groups,
                "reason": "mapping" if matched is not None else "no_matching_mapping",
            },
        )
