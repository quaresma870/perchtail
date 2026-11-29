# Setting up OIDC single sign-on

PerchTail supports single sign-on with OpenID Connect (OIDC), not SAML. Local accounts, including the break-glass super admin, keep working alongside SSO. This guide covers the IdP registration and **Settings → Single sign-on**.

## At a glance

**Settings → Single sign-on** holds one OIDC provider at a time:

| Field | What it is | Where it comes from |
|---|---|---|
| **Display name** | The name on the login page's **Sign in with …** button | Your choice |
| **Issuer URL** | The IdP's OIDC issuer URL, `https://` only | Your IdP — see the per-provider notes below |
| **Client ID** / **Client secret** | PerchTail's OAuth client credentials at the IdP | Created when you register PerchTail at your IdP |
| **Scopes** | OAuth scopes requested at login | Default `openid email profile`; change only if your IdP needs more to emit a group claim |
| **Group claim** (optional) | The ID token claim carrying group membership (e.g. `groups`, `roles`) | Needed for group-to-role mapping and IdP-filled groups |
| **Enabled** | Shows the SSO button and accepts SSO sign-ins | Switch it on after the test below |

The redirect URI, to register at the IdP exactly, is always `{PUBLIC_BASE_URL}/auth/sso/callback` (`PUBLIC_BASE_URL` from the [Quick start](../README.md#quick-start)); there is no field for it.

## 1. Register PerchTail as an OIDC client at your IdP

- **Flow**: Authorization Code (`response_type=code`); no implicit or device flow.
- **Redirect URI**: `{PUBLIC_BASE_URL}/auth/sso/callback`, the real `https://` address users reach (see [reverse proxy + TLS](../README.md#deployment-reverse-proxy-nginx--tls)), not `http://localhost`.
- **Token endpoint authentication**: `client_secret_post` (secret in the POST body, not `Authorization: Basic`); Okta and Auth0-style configurations need this changed.
- **Scopes**: `openid` plus whatever yields `email`; the default covers every provider below. PKCE (`S256`) is always sent, so "require PKCE" can be on.
- **HTTPS**: the issuer and the authorization, token and JWKS endpoints its discovery document names must be `https://`.
- **Public address**: the discovery document, the JWKS and the token request must resolve only to public addresses; PerchTail doesn't follow redirects. For a local test IdP only, `SSO_ALLOW_HTTP_LOCALHOST=true` accepts `http://` on `localhost`, `127.0.0.1` and `::1`, and lets those through the address policy, nothing else ([configuration.md](configuration.md)).
- **Discovery cache**: the discovery document is reused for 10 minutes; saving the provider clears it.
- **Issuer check**: the discovery document's `issuer` must equal **Issuer URL** exactly (a trailing slash aside), or sign-ins and the test are refused and audited (`user.sso_login_failed` reason `issuer_mismatch`, `sso_provider.issuer_mismatch`).
- **Tokens**: signed with an asymmetric algorithm the IdP announces (RS256 if none); `none` and HS* are refused.
- **ID token**: must carry `exp`, `iat`, `iss`, `aud`, `sub` and the `nonce` PerchTail sent, and with several audiences `azp` with PerchTail's client ID; a token without them is refused.

<!-- private -->
- Whatever the IdP calls it ("application," "OAuth client," "OIDC integration"). `openid` is required by the protocol.
- PKCE: `code_challenge_method=S256` with every sign-in and the matching `code_verifier` with the token request, as well as the client secret; IdPs offer "require PKCE" for confidential clients.
- HTTPS: an `http://` issuer is refused when the provider is saved, and the endpoints are checked before every request to the IdP.
- Public address: the discovery document, the JWKS and the token request follow the same address policy as alert webhooks: PerchTail connects to the address it checked. A private, loopback or link-local IdP is refused.
- Signature algorithms: RS*, PS*, ES*, EdDSA, from `id_token_signing_alg_values_supported`.
- Starting a sign-in is limited to 20 a minute per client address (then 429).
- Issuer check: copy it with the same case and path as the IdP publishes it. `sso_provider.issuer_mismatch` is the **Test connection** event.
<!-- /private -->

### How a sign-in maps to an account

- An account is identified by issuer and `sub`; one IdP's user never matches another IdP's account.
- The first sign-in creates it, named after `email` when `email_verified: true`, else `preferred_username`, else `sub`; the username never changes.
- Each sign-in sets the name and email (read-only under **My profile**), leaving out an unverified email or one another account has.
- **Usernames are shared with local accounts** and never linked: a taken username makes the first sign-in fail (`sso.callback.login_failed`). Give local accounts usernames the IdP will never send (not an email address).
- MFA and password changes are for local accounts only; SSO users get any second factor from the IdP. A deactivated account can't sign in with SSO.

<!-- private -->
- The name comes from `name`, or `given_name` and `family_name`; an unverified email is `email_verified: false`. A username is also taken by an SSO account from another issuer; the failed sign-in redirects to the login page with an error.
- An SSO account can't sign in with the local form, and an admin can't give it a password; the TOTP factor under **My profile** exists only for local accounts.
<!-- /private -->

### Sessions and the identity provider

- An SSO sign-in starts an ordinary PerchTail session (`SESSION_TTL_HOURS`, 12 hours; **End unused sessions after**, Settings → Sign-in security, 60 minutes by default); PerchTail doesn't check back with the IdP.
- Signing out of PerchTail doesn't sign out of the IdP; on a shared computer, sign out of the IdP too.
- Signing out of the IdP, or being disabled there, takes effect at the next sign-in; to end access at once, deactivate the account or **End sessions** in **Settings → Users**.
- PerchTail doesn't read `acr` or `amr`: require MFA for its client at the IdP (Entra ID Conditional Access, an Okta sign-on policy, Keycloak's authentication flows).

<!-- private -->
- The session is PerchTail's own, like a local sign-in's: it doesn't follow the IdP session.
- PerchTail doesn't call the IdP's logout endpoint, so while the IdP session lasts the next **Sign in with …** may go through without a password. PerchTail receives no logout from the IdP.
- An SSO sign-in counts as one sign-in, as strong as the IdP's policy makes it; PerchTail assumes nothing about the factors given, since its own MFA is for local accounts only.
<!-- /private -->

## 2. Group-claim to role mapping (optional)

An SSO account's role is set at every sign-in by the mappings: set **Group claim** and add rows under **Group → role mapping** (**+ Add mapping**: **IdP group name** and **Role**). They are evaluated in order, last match wins, new ones at the end.

- **A mapping matches:** that role, overriding one assigned in **Settings → Users**.
- **No mapping matches (or no claim):** the no-access role, new or existing account, audited as `user.sso_role_synced` with reason `no_matching_mapping`.

So removing someone from an IdP group removes the mapped role at their next sign-in; open sessions keep it until they end (deactivate the account for an immediate cut). The last active super admin is never demoted by a sign-in (`sso.role_sync_kept_last_super_admin`); keep a local break-glass super admin anyway. Several IdPs need setup to emit a group claim: see the per-provider notes.

<!-- private -->
Without a group claim or a matching mapping, a role assigned in **Settings → Users** lasts only until the next sign-in; a matching mapping overrides it as long as the user's groups still match. Matching is the same last-match rule as source rules; PerchTail reads the named claim from the ID token. To remove access at once, also remove the user at the IdP. The last super admin keeps the role if their groups no longer give them a super-admin role.
<!-- /private -->

### IdP groups to PerchTail groups

An IdP group can also fill a PerchTail group: an admin with **Manage roles** and **Manage SSO settings** sets **Identity provider group (optional)** in the group's popup on **Settings → Groups** (exact name, one PerchTail group per IdP group; same **Group claim**). At each sign-in the user joins the groups whose IdP group is in their claim and leaves those they joined this way that no longer are; members added by hand stay. Changes are audited as `group_member.add` / `group_member.remove` with `via` `sso`.

The user holds the union of their role and every group. Changing or clearing a group's IdP group removes its SSO members at their next sign-in; **Remove members added by SSO** cuts them at once (those still in the IdP group come back at their next sign-in). See [Groups filled by the identity provider](admin-guide.md#groups-filled-by-the-identity-provider).

<!-- private -->
It works alongside or instead of a role mapping, and runs after the role is set. Name compared exactly, as a mapping's **IdP group name**. Two ways to give access from the IdP: IdP group → role (one role, last match wins) and IdP group → PerchTail group (every matching group, each with its own grants). The union counts groups filled by the IdP or by hand. A membership added by SSO can't be removed on its own, since the next sign-in would add it back; **Remove members added by SSO** removes every member added by SSO.
<!-- /private -->

### Delegated administrators

A non-super-admin with **Manage SSO settings** can only manage mappings to roles within their own access, can't touch a mapping at or after one beyond it, and can't create the provider, change **Issuer URL**, **Client ID** or **Group claim**, or switch it on while such a mapping exists. Only a super admin removes or switches off the provider. Roles beyond their access show as "A role outside your access".

<!-- private -->
"Within their own access": no super-admin role, no global capability they lack, and no capability in a customer, folder or source they don't hold there. "Can't touch" covers create, change, move and delete: since the last matching mapping wins, it would override that mapping, or uncover it, for people in both groups. Such an admin sees every mapping, the foreign role without its name, and **Remove** only on mappings they may remove.
<!-- /private -->

## 3. Test before enabling

1. Fill in the form with **Enabled** off and **Save**.
2. **Test connection** checks the saved discovery document (`{Issuer URL}/.well-known/openid-configuration`), its issuer and endpoints, and the JWKS. It doesn't log in, so it can't catch a wrong client ID or secret; on failure the reason is in the log (`sso.test.failed`, `sso.test.discovery_incomplete`, `sso.test.issuer_mismatch`).
3. Switch on **Enabled** and **Save**; the login page shows **Sign in with** and the display name.

Test with a test user before announcing it, keeping a local super admin session open in another browser.

<!-- private -->
**Test connection** appears once the provider is saved; it checks that the document names the configured issuer and the authorization, token and JWKS endpoints, then fetches the JWKS. On failure the page only says so.
<!-- /private -->

## Per-provider notes

### Azure AD / Entra ID

- **Issuer URL**: `https://login.microsoftonline.com/{tenant-id}/v2.0`
- **App registrations** → **New registration**, platform **Web**. **Certificates & secrets** → **New client secret**: note its expiry.
- **Groups**: **Token configuration** → **Add groups claim** emits group object IDs (GUIDs) by default; map those GUIDs (or configure a claim transformation). Accounts in more than 200 groups get an overage indicator instead, with no fallback: they sign in with no access and leave every IdP-filled group (memberships added by hand stay).

<!-- private -->
The redirect URI is as above. Entra ID secrets aren't permanent. The GUIDs come instead of display names; PerchTail does no Microsoft Graph lookup for overage ("groups overage" indicator), so group mapping doesn't work for such accounts.
<!-- /private -->

### Okta

- **Issuer URL**: `https://{yourOktaDomain}/oauth2/default` (or your custom authorization server's).
- **Applications** → **Create App Integration** → **OIDC — Web Application**.
- **Groups**: Okta's default authorization server sends no groups claim until you add one: **Security** → **API** → authorization server → **Claims**, e.g. `groups`, for the ID token, with a filter (`.*` or a prefix).

### Google Workspace

- **Issuer URL**: `https://accounts.google.com`
- **Google Cloud Console** → **APIs & Services** → **Credentials** → **OAuth client ID**, **Web application**.
- **No group mapping**: Google's ID tokens carry no groups, so SSO accounts sign in with the no-access role.

<!-- private -->
Group membership is exposed separately via the Admin SDK Directory API, and PerchTail only reads the ID token's own claims.
<!-- /private -->

### Keycloak / Authentik

- **Issuer URL**: `https://{host}/realms/{realm}` (Keycloak) or `https://{host}/application/o/{app-slug}/` (Authentik).
- Groups: Keycloak, a client scope with a **Group Membership** mapper (claim `groups`); Authentik, a **Property Mapping** scope mapping `request.user.ak_groups` (or similar) to `groups`.

<!-- private -->
Both support a group claim out of the box, more directly than the SaaS IdPs above. Keycloak's mapper: name `groups`, token claim name `groups`. Authentik's mapping is on the OAuth2/OIDC provider.
<!-- /private -->

## Troubleshooting

- **"SSO sign-in failed"** (`#/login?sso_error=1`): the reason is only in the log (`docker compose logs perchtail`, `LOG_DIR`, or the **PerchTail application logs** system source for a super admin) and audited as `user.sso_login_failed`:
  - `sso.callback.idp_error`: the IdP returned an error (`error`, `error_description`, cut to 200 characters);
  - `sso.callback.state_cookie_mismatch`, `sso.callback.invalid_state`: over 10 minutes, or the state cookie was lost;
  - `sso.callback.login_failed` (`error` field): token exchange, invalid ID token, deactivated account or taken username;
  - `sso.callback.issuer_mismatch`, `sso.callback.config_unreadable` (`ERROR`): see the issuer check and the last item.
- **The button returns at once with "SSO sign-in failed"**: `sso.login.discovery_failed` (check **Issuer URL** and that the host can reach the IdP), `sso.login.issuer_mismatch` (copy the IdP's `issuer` exactly), `sso.login.insecure_idp_url` (not `https://`).
- **"Too many sign-in attempts. Try again later."**: over 20 sign-ins started from that address in a minute; wait.
- **`unexpected audience in ID token`**: wrong **Client ID** (e.g. Okta's API Access Management client instead of the web app's).
- **A user's role reverts after a manual change**: expected; change the mappings or the user's IdP groups.
- **"resolves to a disallowed address"** (`sso.login.discovery_failed`, or `sso.test.failed` with `UnsafeWebhookURLError`): the IdP or an endpoint resolves to a private, loopback or link-local address.
- **"The saved client secret can't be decrypted with the current key; enter it again"**: `CREDENTIAL_ENCRYPTION_KEY` or the salt changed outside `python -m app.rotate_credential_key`. Re-enter issuer URL, client ID, scopes, group claim and secret, and **Save** (an empty group claim gives every SSO user **No Access**). Until then SSO sign-ins fail (`secret_unreadable`).

<!-- private -->
- The browser gets no detail on purpose: a detailed OIDC error is diagnostic information, not something to hand to an unauthenticated browser. The callback events above are at `WARNING` unless marked. The system source reads `LOG_DIR` and is opened in the **Viewer** by a super admin who can still sign in with a local account.
- The immediate return means PerchTail couldn't start the sign-in, without showing the IdP's page; `sso.login.discovery_failed` is at `ERROR` and means it couldn't fetch the discovery document; with `sso.login.issuer_mismatch` the document names another issuer; `sso.login.insecure_idp_url` covers the issuer or an endpoint its discovery document names.
- The audience error: the **Client ID** doesn't match the `aud` claim the IdP issued; check you copied the right client ID, not a related one.
- The role reverts because the mappings set an SSO account's role at every sign-in, and with no match it is the no-access role; change them rather than the role in PerchTail.
- "disallowed address" appears after **Test connection** as `sso.test.failed`; PerchTail refuses such addresses (see the public-address rule).
- The undecryptable secret: the other fields were saved with it, so they must all be entered again; the failures are audited as `user.sso_login_failed` with the reason `secret_unreadable`.
<!-- /private -->
