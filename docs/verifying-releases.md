# Verifying a release

Every release's image is signed with [cosign](https://docs.sigstore.dev/cosign/) (keyless), the image, agent binaries and Helm chart carry GitHub build provenance, and CycloneDX SBOMs list their contents. Examples use `1.0.0`: use your version.

## What a release contains

| Asset | What it is | Check |
|---|---|---|
| `ghcr.io/quaresma870/perchtail:<version>` | Container image (amd64, arm64) | cosign, provenance |
| `perchtail-image.json`, `.sig` | The image's digest, signed with the release key | Ed25519 |
| `perchtail-agent-<version>-<os>-<arch>` | Agents: `linux-amd64`, `linux-arm64`, `windows-amd64.exe` | provenance, signed `SHA256SUMS` |
| `oci://ghcr.io/quaresma870/charts/perchtail:<version>`, `perchtail-<version>.tgz` | Helm chart, registry and asset (from 1.0.0) | provenance, signed `SHA256SUMS` |
| `SHA256SUMS`, `SHA256SUMS.sig` | Checksums of agents and chart, signed with the release key | Ed25519 |
| `perchtail-<version>.sbom.cyclonedx.json` | SBOM of the image | |
| `perchtail-backend-…`, `perchtail-frontend-…`, `perchtail-agent-<version>.sbom.cyclonedx.json` | SBOMs of the backend, frontend and agent dependencies | |

## The container image

### Signature (cosign)

Proves the image was built by this repository's release workflow from a release tag or the `dev`, `main` or a `hotfix/` branch:

```bash
cosign verify ghcr.io/quaresma870/perchtail:1.0.1 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github\.com/quaresma870/perchtail/\.github/workflows/release\.yml@refs/(tags/v[0-9].*|heads/(dev|main|hotfix/.+))$'
```

Anything but exit code 0 (with the verified signatures printed) means: don't run it. To run exactly what you verified, use the digest from `perchtail-image.json` or cosign's output:

```yaml
image: ghcr.io/quaresma870/perchtail@sha256:<digest>
```

### Build provenance

Records the repository, commit and workflow that built the image; check it with the [GitHub CLI](https://cli.github.com/):

```bash
gh attestation verify oci://ghcr.io/quaresma870/perchtail:1.0.1 --repo quaresma870/perchtail
```

### The signed image manifest

`perchtail-image.json.sig` is the Ed25519 signature of `perchtail-image.json` with the release key. With the public key from the release's tag and OpenSSL 3.0+:

```bash
curl -fsSLO https://raw.githubusercontent.com/quaresma870/perchtail/v1.0.1/agent/internal/agent/upgrade_signing_key.pub
openssl pkeyutl -verify -pubin -inkey upgrade_signing_key.pub -rawin \
  -in perchtail-image.json -sigfile perchtail-image.json.sig
```

## Push-agent binaries

Checksums, their signature, then (optionally) the binary's provenance:

```bash
sha256sum --ignore-missing -c SHA256SUMS
openssl pkeyutl -verify -pubin -inkey upgrade_signing_key.pub -rawin \
  -in SHA256SUMS -sigfile SHA256SUMS.sig
gh attestation verify perchtail-agent-1.0.1-linux-amd64 --repo quaresma870/perchtail
```

Agents check this signature themselves, with their built-in key, before a portal upgrade.

## The Helm chart

From 1.0.0 on, every release (release candidates included) publishes the chart ([kubernetes.md](kubernetes.md)) at `oci://ghcr.io/quaresma870/charts/perchtail` and as `perchtail-<version>.tgz`. Check its provenance in the registry, or on the file (`helm pull` gives the same file; examples use `1.0.0`):

```bash
gh attestation verify oci://ghcr.io/quaresma870/charts/perchtail:1.0.1 --repo quaresma870/perchtail
helm pull oci://ghcr.io/quaresma870/charts/perchtail --version 1.0.0
gh attestation verify perchtail-1.0.0.tgz --repo quaresma870/perchtail
```

The file is also in `SHA256SUMS`: check it as for the agents. Install what you verified with `helm install perchtail ./perchtail-1.0.0.tgz -n perchtail -f values.yaml`; to pin the image by digest, set `image.digest` from `perchtail-image.json` after checking the image.

## SBOMs

Feed the SBOMs to your vulnerability tool (`trivy sbom`, `grype sbom:`, Dependency-Track) to see whether a new advisory affects your version:

```bash
trivy sbom perchtail-1.0.0.sbom.cyclonedx.json
```

## Building from source

`requirements.txt` pins every package with its hash and the image installs it with `pip --require-hashes`; a from-source install can do the same ([install-from-source.md](install-from-source.md)).

