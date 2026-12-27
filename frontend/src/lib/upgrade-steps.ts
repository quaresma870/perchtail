// The upgrade steps the Updates card shows, matching how this
// instance was installed. Kept in step with the README (Docker), the
// "Upgrading" sections of docs/kubernetes.md and
// docs/install-from-source.md. From source, the release's source archive is
// installed once its checksum and the signature over SHA256SUMS check out. All start with an encrypted pre-upgrade
// backup (docs/backup-and-restore.md), the one to restore to roll the
// upgrade back, made once maintenance mode is on (`python -m app.maintenance`,
// docs/upgrade.md), so nothing is written after it; maintenance is turned off
// once the new version answers. On Kubernetes, `digest` is the image digest the server
// verified against the release key (app/release_keys.py): the upgrade is
// pinned to it, and without it the chart installs the release's tag.

import type { InstallMethod } from './types'

const IMAGE = 'ghcr.io/quaresma870/perchtail'
const CHART = 'oci://ghcr.io/quaresma870/charts/perchtail'
const DOCS = 'https://github.com/quaresma870/perchtail/blob'
const RELEASES = 'https://github.com/quaresma870/perchtail/releases/download'

// The guide the card links to under the steps, at the new version's tag;
// null when the steps are all there is.
export function upgradeGuide(installMethod: InstallMethod, version: string): string | null {
  return installMethod === 'kubernetes' ? `${DOCS}/v${version}/docs/kubernetes.md#upgrading` : null
}

const DIGEST = /^sha256:[0-9a-f]{64}$/

// A command run as PerchTail's user with its environment, as the install
// guide runs it (the commands refuse root).
const asPerchtail = (args: string) => [
  'sudo systemd-run --pipe --wait --uid=perchtail --gid=perchtail \\',
  '  -p EnvironmentFile=/etc/perchtail/perchtail.env -p WorkingDirectory=/opt/perchtail/backend \\',
  `  /opt/perchtail-venv/bin/python ${args}`,
]

export function upgradeSteps(
  installMethod: InstallMethod,
  version: string,
  digest: string | null = null,
): string {
  if (installMethod === 'kubernetes') {
    const pinned = digest !== null && DIGEST.test(digest)
    const helm = `helm upgrade perchtail ${CHART} --version ${version} -n <namespace> -f <your values file>`
    return [
      '# Maintenance mode, then a backup to roll back to:',
      'kubectl -n <namespace> exec deploy/perchtail -- python -m app.maintenance on',
      'kubectl -n <namespace> exec deploy/perchtail -- python -m app.backup create --reason pre-upgrade',
      '# With the values file you installed with:',
      pinned ? `${helm} --set image.digest=${digest}` : helm,
      '# Wait for the new pod; /readyz then names the new version:',
      'kubectl -n <namespace> rollout status deploy/perchtail',
      'kubectl -n <namespace> exec deploy/perchtail -- python -m app.maintenance off',
      ...(pinned
        ? [
            '# Optional, check the image and the chart yourself (docs/verifying-releases.md):',
            `#   cosign verify ${IMAGE}@${digest} --certificate-oidc-issuer https://token.actions.githubusercontent.com --certificate-identity-regexp '^https://github\\.com/quaresma870/perchtail/\\.github/workflows/release\\.yml@refs/(tags/v[0-9].*|heads/(dev|main|hotfix/.+))$'`,
            `#   gh attestation verify ${CHART}:${version} --repo quaresma870/perchtail`,
          ]
        : []),
    ].join('\n')
  }
  if (installMethod === 'docker') {
    return [
      '# In the folder with docker-compose.yml:',
      'docker compose exec -u perchtail perchtail python -m app.maintenance on',
      'docker compose exec -u perchtail perchtail python -m app.backup create --reason pre-upgrade',
      'docker compose stop perchtail',
      '# Set PERCHTAIL_IMAGE in .env to:',
      `#   ${IMAGE}:${version}`,
      'docker compose pull && docker compose up -d',
      '# Once /readyz names the new version:',
      'docker compose exec -u perchtail perchtail python -m app.maintenance off',
    ].join('\n')
  }
  return [
    `PERCHTAIL_VERSION=${version}`,
    'mkdir -p ~/perchtail-build && cd ~/perchtail-build',
    '# The source archive and the signed checksums of the release:',
    'for f in "perchtail-$PERCHTAIL_VERSION-source.tar.gz" SHA256SUMS SHA256SUMS.sig; do',
    `  curl -fsSLO "${RELEASES}/v$PERCHTAIL_VERSION/$f"`,
    'done',
    '# Checked with the release key of the version installed now:',
    'openssl pkeyutl -verify -pubin -inkey /opt/perchtail/agent/internal/agent/upgrade_signing_key.pub \\',
    '  -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig',
    'sha256sum --ignore-missing -c SHA256SUMS',
    'rm -rf "perchtail-$PERCHTAIL_VERSION" && tar -xzf "perchtail-$PERCHTAIL_VERSION-source.tar.gz"',
    '(cd "perchtail-$PERCHTAIL_VERSION/frontend" && npm ci && npm run build)',
    '',
    ...asPerchtail('-m app.maintenance on'),
    ...asPerchtail('-m app.backup create --reason pre-upgrade'),
    'sudo systemctl stop perchtail',
    'sudo rsync -a --chown=root:root --delete --exclude frontend/node_modules "perchtail-$PERCHTAIL_VERSION/" /opt/perchtail/',
    'sudo /opt/perchtail-venv/bin/pip install --require-hashes -r /opt/perchtail/backend/requirements.txt',
    'sudo systemctl start perchtail          # migrates on start',
    '# Ready when this names the new version:',
    'curl -s http://127.0.0.1:8000/readyz',
    ...asPerchtail('-m app.maintenance off'),
  ].join('\n')
}
