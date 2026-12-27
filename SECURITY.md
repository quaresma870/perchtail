# Security policy

PerchTail is designed to hold credentials for production systems (SSH keys, SMB and WinRM passwords) and to gate access to potentially sensitive log content via RBAC. Security issues here have real consequences — please report them responsibly rather than as a public issue or PR.

## Support and end of life

A release line is in one of three states:

- **Active support:** it gets bug fixes and security fixes.
- **End of support:** it gets security fixes only.
- **End of life:** it gets no fixes. Its release, container image, signatures and SBOM stay available, so it can still be installed, rolled back to and verified.

No release is ever deleted. Fixes ship as a new patch release of a supported line, within the times in [Response times](#response-times), so an install stays supported by running the latest patch release of its line.

**From 1.0 on**, the latest minor release is always in active support. When the next minor is published, the previous one keeps active support for 6 more months, gets security fixes only until 12 months, and then reaches end of life. Both periods count from the release of the minor that replaced it. For example, 1.1 was released on 2026-12-27, so 1.0 is in active support until 2027-06-27, gets security fixes only until 2027-12-27, and reaches end of life after that.

| Release line | State |
|---|---|
| 1.1 | Active support, as the latest release. |
| 1.0 | Active support until 2027-06-27, then security fixes only until 2027-12-27, then end of life. |
| Before 1.0.0 | End of life since 1.0.0 was released on 2026-12-11. |

One exception to the rule that fixes ship as a new patch release of a supported line: 1.0.x doesn't get the security fixes for anything confirmed before 1.1.0 was released, so upgrade to the latest 1.1 release to get them. For vulnerabilities confirmed after that, 1.0 keeps the support and the dates above.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security reports. Instead:

1. Use [GitHub Security Advisories](../../security/advisories/new) on this repo (private by default), or
2. Email [security@perchtail.com](mailto:security@perchtail.com).

Please include what you found, how to reproduce it, and its potential impact. Reports are acknowledged as soon as possible.

## Response times

A confirmed vulnerability in anything PerchTail ships, the optional updater apart (see below), is fixed in a published release within a time that depends on its severity: **3 days** when it's critical, **7 days** when it's high, and **30 days** when it's medium or low.

The clock starts when the report is confirmed or the advisory for a dependency is published; for a dependency whose fix isn't out yet, it starts when the fix is published. A critical issue with a workaround gets an advisory describing it as soon as it's confirmed, ahead of the release. A vulnerability that only affects development tooling (tests, linters, the build) is fixed in the code within the same times, without a release of its own.

"Anything PerchTail ships" is the same whichever way it's deployed (Docker Compose, k3s or any other Kubernetes, or from source):

- the server's Python packages;
- the frontend's npm packages, built into the bundle the server serves;
- the push agent: its Go modules and the Go standard library it's built with;
- the container image: its base image and OS packages;
- the GitHub Actions that build and sign releases.

The packages and the container image are checked on every push and pull request, and again every day against `main`, the latest release's agent binaries and the published image, so a new advisory is caught even when nothing in PerchTail changes. The GitHub Actions are pinned to a commit, and the workflows are audited on every push and pull request. Each release also carries an SBOM, so you can match its components against your own scanner's findings.

The optional updater (`perchtail-updater`, `perchtail-updater-kubernetes` and its chart), new in 1.1.0, isn't covered by these times yet: it isn't in the daily scans. Report a vulnerability in it the same way; it is fixed as soon as possible, and for the parts taken from other projects, once they publish a fix.

## Scope

Particularly interested in reports involving:

- Credential storage or the encryption-at-rest mechanism for source credentials
- RBAC/grant-resolution logic — anything that lets a role reach an environment or source it wasn't granted
- Auth provider implementations (local and OIDC) — session handling, token validation, SSO callback handling
- Redaction: anything that lets content a redaction rule should replace reach a browser, a download or a webhook in clear
- Path traversal or injection via rule patterns, source configuration, or the archive browse/download endpoints, including a symlink or junction that reaches a file the rules hide
- Anything that could turn a read-only viewing feature into a write path back to a source (this project's core invariant is that it never writes to sources)

## Disclosure

Coordinated disclosure is appreciated — please allow time for a fix before any public write-up. Credit is happily given in the release notes unless you'd prefer to stay anonymous.
