# The updater

The updater is the service that does a [one-click upgrade](upgrade.md#one-click-upgrade). PerchTail itself runs without the rights to replace its own version: no Docker socket, no write access to its code, a read-only root filesystem. The updater is installed apart, by the operator, and is the only one with that power. It decides on its own which image to install and from where; PerchTail can only ask it to prepare a version, to switch, to cancel, and how things stand.

Whoever controls the updater controls the host it runs on (on Kubernetes, PerchTail's namespace, see [What a compromised updater can do](#what-a-compromised-updater-can-do)): keep its token as secret as `CREDENTIAL_ENCRYPTION_KEY`, publish no port for it, and reach it only from PerchTail.

## Who controls what

- **The operator** installs the updater, gives PerchTail its address and token (`UPDATER_URL`, `UPDATER_TOKEN` or `UPDATER_TOKEN_FILE`, [configuration.md](configuration.md#updates-and-agent-upgrades)) and can turn the one-click upgrade off from the server with `ONE_CLICK_UPGRADE=off`.
- **A super admin** turns on the switch under **Settings → Backups and updates → Updates** and starts an upgrade with the password and authentication code.
- **PerchTail** sends only a version number. It never sends an image, a digest, a URL or container options.
- **The updater** reads the running version itself, refuses anything that isn't a newer final release of the same major version, checks the release's signatures, and installs the image by its verified digest.

## API v1

Every request carries `Authorization: Bearer <token>`, compared in constant time. Bodies are one JSON value, at most 1 KiB; an unknown field, a field given twice or a field name in other letter case (`Version` for `version`) is refused with 400 `invalid_body`. Errors answer `{"error": "<code>"}`. While the updater's state file can't be trusted ([The state file](#the-state-file)), `GET /v1/status` also has `"state_untrusted": true`, and every `POST` below answers 409 `state_untrusted`.

| Request | Answer |
|---|---|
| `GET /v1/status` | `updater_version`, `backend` (`docker` or `kubernetes`), `current_version` (empty when the updater can't tell it, see [The running version](#the-running-version)), `current_digest`, `keys` (fingerprints of the primary and reserve release keys), `attempts_left_24h`, `install`: whether the updater can upgrade this install (`supported`, and `reason` when it can't: `not_helm_managed`, `gitops_managed` or `unsupported_layout`, null otherwise; always supported with the `docker` backend), and `attempt`: the running or last attempt (`id`, `version`, `state`, `step`, `started_at`, `finished_at`, `result`, `reason`, `key`), or null. |
| `POST /v1/upgrades` `{"version": "X.Y.Z"}` | 202 `{"id": "<uuid>"}`, or 409 with `busy`, `not_newer`, `not_final`, `major_change`, `rate_limited` or `current_unknown` (the running version can't be told, or PerchTail isn't running and ready), or with the `install` reason of an install it can't upgrade, before anything is downloaded. |
| `POST /v1/upgrades/{id}/switch` | 202, only in the `ready` state. |
| `POST /v1/upgrades/{id}/cancel` | 202, only in `preparing` or `ready`. |

## The states of an attempt

`preparing` (the release is checked and downloaded; PerchTail keeps serving) → `ready` → `switching` (PerchTail is stopped and the new version started) → `health_check` (the new version must answer `/readyz` in time, running the verified image) → `succeeded`.

From `switching` or `health_check`, a new version that doesn't start or isn't ready in time goes to `rolling_back` (the previous version is started again by its exact digest, and restores the `pre-upgrade` backup before it starts) → `rolled_back`, with `reason` `start_failed`, `not_ready` or `version_mismatch`. On Kubernetes, a rollback whose previous version comes back on another digest ends `failed` with `version_mismatch` instead ([Kubernetes](#kubernetes)). The reason is already given in `rolling_back`, so the previous version, which starts before the rollback ends, can record it.

An attempt that fails before PerchTail is stopped, or whose rollback doesn't become ready either, ends `failed` with a `reason`; one cancelled before the switch ends `cancelled`. The updater never drops an attempt on its own: PerchTail cancels one it finds in `preparing` or `ready` that it didn't start or no longer follows (it restarted after asking, or the cancel after a failed backup didn't arrive) and records it as `interrupted`. The updater keeps its state in a file of its own volume, so it survives its own restart.

At most 5 attempts start in 24 hours (`rate_limited`); `attempts_left_24h` says how many remain. A start dated in the future in the state file is ignored, and the count starts again after a reset of the state ([The state file](#the-state-file)).

### The state file

The updater keeps the current or last attempt (with the verified image and chart, and where a rollback goes back to), the starts of the last 24 hours and, on Docker, the release it installed last in `state.json` in its volume (mode 0600). The file carries an HMAC-SHA256 (`mac`) over all of it, with a key derived from the updater's token (HKDF-SHA256, used for nothing else), written again at each change. The release is verified only while an attempt is prepared, so the MAC is what makes sure an attempt that reaches the switch is the one the updater prepared: one written into the volume by hand is never installed.

- **The MAC is right**: the updater goes on as the file says.
- **No MAC, without an attempt under way** (none, or one that ended): the file is signed at the start (`updater.state_signed`), without the release it says was installed last (`installed`), which nothing vouches for: `installed_dropped` in the log says whether there was one, and the running version is read from the image's label until the next upgrade ([The running version](#the-running-version)).
- **The MAC isn't right**, because the file was changed or the token was changed, **or no MAC with an attempt under way** (`preparing`, `ready`, `switching`, `health_check` or `rolling_back`): the updater starts, so PerchTail can still ask its status, but it resumes nothing, starts and switches nothing, and writes nothing: `GET /v1/status` says `"state_untrusted": true`, every `POST /v1/upgrades…` answers 409 `state_untrusted`, and `updater.state_untrusted` (ERROR, without the file's content) is logged at each start.

On reading, an attempt under way whose `id` isn't a UUID, whose `version` isn't a final release written as the updater writes it, whose `chart` isn't a plain file name, or whose saved revision isn't one of the release's (Kubernetes) ends `failed` with `interrupted`, logged as `updater.state_invalid` (WARN, with the field).

**Changing the token, or a file that was changed.** Change the updater's token only while no upgrade is under way: the state's MAC then no longer verifies. To start again from an untrusted state, set `UPDATER_RESET_STATE=true`, start the updater, then remove the variable and restart it. At that start the untrusted file is set aside, renamed `state.json.untrusted-<UTC time>` (0600, never removed; the chart packages in `charts/` stay as they are), and a new, signed state begins, logged as `updater.state_reset` (WARN, with the name of the file set aside). An attempt that was under way ends `failed` with `interrupted` in the new state, with only its id and version; on Kubernetes, a release left with a `pending-upgrade` or `pending-install` revision is rolled back to the revision before it that was deployed, read from the release's history, never from the file set aside (`updater.state_reset_rollback`); a release left with a `pending-rollback` revision is not rolled back, as the revision deployed before it may be the version that failed: `updater.state_reset_pending_rollback` (WARN) names the pending revision and, when Helm's history says it, the revision the interrupted rollback was going back to (`target_revision`), and the release is rolled back by hand ([Rolling back](upgrade.md#rolling-back)); nothing else is undone. The count of 5 attempts in 24 hours starts again. A valid state is never set aside, whatever the variable says, and while the variable is set every start logs `updater.state_reset_still_set` (WARN) to have it removed.

Replace the updater with a newer one only while no upgrade is under way.

The updater's volume holds the state and the chart packages to install: protect it, and its backups, as you protect the token.

## What the updater checks

Before anything is stopped, in the `preparing` state:

1. **The version**: a final release (`X.Y.Z`), of the same major version as the running PerchTail and newer than it. The updater reads the running version itself, from what PerchTail can't change ([The running version](#the-running-version)); PerchTail's word for it, its own or its `/readyz` answer, isn't taken.
2. **The download**, from a fixed origin only: `perchtail-image.json` and `perchtail-image.json.sig` from `https://github.com/quaresma870/perchtail/releases/download/v<version>/`, following redirects only to GitHub's download hosts, at most 64 KiB for the manifest and 4 KiB for the signature.
3. **The release key**: the Ed25519 signature of `perchtail-image.json` verifies with the primary or the reserve release key, the same keys the push agents trust. `key` in the status says which (`signature_invalid` otherwise).
4. **The manifest**, read strictly: exactly `version`, `image` and `digest`; the version asked for; the image `ghcr.io/quaresma870/perchtail`; a `sha256:` digest (`manifest_invalid` otherwise).
5. **The image's cosign signature**: the keyless signature attached to the image at that digest in `ghcr.io`, with a certificate from Sigstore's Fulcio issued by `https://token.actions.githubusercontent.com` to the release workflow (`https://github.com/quaresma870/perchtail/.github/workflows/release.yml`, from the version's tag or from `dev`, `main` or a `hotfix/` branch), logged in Rekor. The image carries several Sigstore bundles (its signature and its build provenance, among others): the updater verifies each and takes only one whose verified statement has the predicate type `https://sigstore.dev/cosign/sign/v1`, so the provenance doesn't count as a signature and a bundle it can't read or verify doesn't stop the upgrade while another one is the signature. Sigstore's trusted root comes from its TUF repository, starting from the root built into the updater, and is cached in the updater's volume (`cosign_invalid` otherwise). The two signatures are independent: a stolen release key isn't enough without the workflow, and the workflow alone doesn't choose what the manifest says.
6. **The pull**, by the verified digest; the new container always refers to the digest, never to a tag (`pull_failed` otherwise). The `kubernetes` backend pulls nothing ahead (that would take the right to create pods directly): the node pulls the image when the new pod starts, and an image it can't pull is `start_failed` and rolled back.

A failure to download any of it is `download_failed`.

A backend that installs PerchTail's Helm chart also checks the release's chart, from the same origin: `SHA256SUMS` (at most 64 KiB) and its Ed25519 signature `SHA256SUMS.sig` with the same release keys (`signature_invalid` otherwise); `perchtail-<version>.tgz` listed in it exactly once, on a line of 64 lowercase hexadecimal digits, two spaces and the name; the package (at most 1 MiB) with that SHA-256; and its `perchtail/Chart.yaml`, a regular file of at most 64 KiB, with `name: perchtail` and `version` and `appVersion` the version asked for (`chart_invalid` otherwise).

## Network access

The updater needs to reach `github.com`, GitHub's download hosts (`objects.githubusercontent.com`, `release-assets.githubusercontent.com`), `ghcr.io` with `pkg-containers.githubusercontent.com`, and Sigstore's TUF repository (`tuf-repo-cdn.sigstore.dev`); the `kubernetes` backend also reaches the cluster's API server (`KUBERNETES_SERVICE_HOST`), and nothing else. From the first upgrade it prepares, the updater also refreshes Sigstore's trusted root from that repository once a day, until it restarts. Without that access, use the steps by hand in [upgrade.md](upgrade.md).

## Configuration

| Variable | Default | Effect |
|---|---|---|
| `UPDATER_TOKEN_FILE` | none, required | The file holding the token PerchTail sends, at least 32 characters (`openssl rand -base64 32`). |
| `UPDATER_LISTEN` | `:8080` | The address the API listens on. Publish no port for it. |
| `UPDATER_STATE_DIR` | `/var/lib/perchtail-updater` | The updater's volume: its state file and Sigstore's trusted root. |
| `UPDATER_RESET_STATE` | `false` | `true`, read at the start only, sets aside an untrusted state file (its MAC isn't right, or it has no MAC and an attempt under way) and begins a new one ([The state file](#the-state-file)); a valid state is never touched. Remove it once the updater has started. |
| `UPDATER_BACKEND` | `docker` | The kind of install it upgrades: `docker` ([Docker Compose](#docker-compose)) or `kubernetes` ([Kubernetes](#kubernetes)). |
| `PERCHTAIL_UPDATER_READY_TIMEOUT` | `15` | Minutes, from 2 to 60, a started version has to be ready with its version before it is rolled back. |
| `UPDATER_DOCKER_SOCKET` | `/var/run/docker.sock` | The Docker Engine's socket. |
| `UPDATER_COMPOSE_PROJECT` | the updater's own | The Compose project whose PerchTail it upgrades; by default read from the updater's own container. |
| `UPDATER_SERVICE` | `perchtail` | The PerchTail service in that project. |
| `UPDATER_ENV_FILE` | `/compose/.env` | The project's `.env`, where the updater sets `PERCHTAIL_IMAGE` after a successful upgrade. |
| `UPDATER_HELM_RELEASE` | none, required with `kubernetes` | The Helm release of PerchTail's chart that the updater upgrades; without it the updater doesn't start. |
| `UPDATER_NAMESPACE` | the updater's pod's | The namespace of that release, by default read from `/var/run/secrets/kubernetes.io/serviceaccount/namespace`. |
| `UPDATER_GITOPS` | `false` | `true` declares the install managed by GitOps: the updater then refuses every upgrade (`gitops_managed`). |
| `UPDATER_HELM` | `/usr/local/bin/helm` | The `helm` binary, by its absolute path. |

The updater logs each change of an attempt's state as one JSON line on standard output (`updater.attempt`, with `attempt_id`, `state`, `step` and `reason`), never the token. A release it accepts is logged as `updater.release_verified`, with `attempt_id`, `version`, `digest`, `key` (`primary` or `reserve`, `test` in the test build) and `cosign` (`verified`, `skipped` in the test build); one it refuses as `updater.release_refused`, with the error.

PerchTail's side of the flow, its prechecks and its audit events are described in [upgrade.md](upgrade.md#one-click-upgrade).

Before the `pre-upgrade` backup, PerchTail waits up to 30 seconds for requests that are running to answer. A request counts until its answer starts: a download or a folder ZIP already being sent goes on during the backup, and the audit entries such a ZIP writes at its end (the files it left out, and why it ended early if it did) are not in the backup. After a rollback only those entries are missing; the downloads themselves change nothing in the database.

A build with the Go tag `updater_testkeys` exists only for the upgrade test and is never published: it trusts a test release key (`UPDATER_TEST_RELEASE_KEY_FILE`) and a test release server (`UPDATER_TEST_RELEASE_BASE`, `UPDATER_TEST_IMAGE_REPOSITORY`) and skips the cosign signature, nothing else. It says so in a `updater.test_build` warning at startup and with `"test_build": true` in `GET /v1/status`; the release workflow refuses to publish one.

## Docker Compose

The `perchtail-updater` image (`ghcr.io/quaresma870/perchtail-updater`, signed and attested like PerchTail's, [verifying-releases.md](verifying-releases.md)) runs from `docker-compose.updater.yml`: as uid 65532 with a read-only root filesystem, no capabilities, `no-new-privileges` and no published port, with the Docker socket through the socket's group (`DOCKER_SOCKET_GID`), the project's folder at `/compose`, the token as a Compose secret and a volume of its own for its state. Setting it up, and what a switch does, are in [upgrade.md](upgrade.md#one-click-upgrade-with-docker).

The updater is the only part of PerchTail that holds the Docker socket, so run exactly the image you checked. `docker-compose.updater.yml` names it by its version's tag unless `PERCHTAIL_UPDATER_IMAGE` is set; pin it by digest instead, the digest that `perchtail-updater-image.json` names, once that file's signature is checked with the release key ([verifying-releases.md](verifying-releases.md#the-updaters-image)):

```bash
VERSION=1.1.0
curl -fsSLO "https://github.com/quaresma870/perchtail/releases/download/v${VERSION}/perchtail-updater-image.json"
curl -fsSLO "https://github.com/quaresma870/perchtail/releases/download/v${VERSION}/perchtail-updater-image.json.sig"
curl -fsSLO "https://raw.githubusercontent.com/quaresma870/perchtail/v${VERSION}/agent/internal/agent/upgrade_signing_key.pub"
openssl pkeyutl -verify -pubin -inkey upgrade_signing_key.pub -rawin \
  -in perchtail-updater-image.json -sigfile perchtail-updater-image.json.sig
echo "PERCHTAIL_UPDATER_IMAGE=$(jq -r '.image + "@" + .digest' perchtail-updater-image.json)" >> .env
```

Add the line only if `openssl` prints `Signature Verified Successfully`, and replace an earlier `PERCHTAIL_UPDATER_IMAGE` line rather than adding a second one. Repeat it when you install a newer updater.

It talks to the Docker Engine API 1.44 (Docker Engine 25 or later) and only ever acts on the PerchTail container of its project and the copy it makes: it lists, inspects, stops, renames, creates, starts and removes those, pulls the verified image by digest, and runs the `/readyz` check inside the container, as PerchTail's own user (uid 10001), never root. Removing a container keeps its volumes.

### The running version

On Docker, the updater reads the running version from the image the PerchTail container runs, as the Docker Engine describes it, never from the container: what `/readyz` answers there only tells it whether PerchTail is ready. In this order:

1. **The image it installed last.** After a successful upgrade, the updater records the digest it installed and its version in its state file (`installed` in `state.json`, in its volume, so it outlasts the updater's restart). While the running image has that digest, that is the running version. A record it can't write is logged as `updater.installed_not_recorded`; the upgrade stands, and the label below is read instead. The record is ignored while the state file can't be trusted, and is lost when the state is reset or when a file without a MAC is signed ([The state file](#the-state-file)): the label below is then read until the next upgrade.
2. **The image's `org.opencontainers.image.version` label**, which every published PerchTail image carries. An image built from the source carries none unless it is given one (`docker build --label org.opencontainers.image.version=<version>`).
3. **Neither**: the version is unknown. `current_version` is empty in `GET /v1/status`, PerchTail's `updater_install_supported` precheck fails with "The updater can't tell which version this install runs: upgrade it by hand.", and `POST /v1/upgrades` is refused with `current_unknown`. Upgrade by hand ([upgrade.md](upgrade.md)).

After the switch, the new container is accepted only once it is ready and runs the image of the verified digest, as the Engine knows it (`version_mismatch` otherwise); the version it answers isn't compared. A restart of the updater during a switch keeps a new container likewise only when it runs that image.

It writes `PERCHTAIL_IMAGE` in `.env` by rewriting the file in place, so its owner, group and mode never change; every other line stays as it was. Before it touches the file, it writes the new content to `env-write.json` (mode 0600) in its state volume, and deletes it once `.env` is written; if the updater stops in the middle, it finishes the write when it starts again (`updater.env_write_resumed` in its log). A journal it can't read is left where it is, logged as `updater.env_write_journal_unreadable`, and doesn't keep it from starting. The file must be writable by uid 65532 or group 65532, e.g. `sudo chgrp 65532 .env && sudo chmod g+rw .env`. The updater checks that it can write `.env` and its state volume before it stops PerchTail; if it can't, the attempt ends `env_not_writable` and the running version is left as it is.

The reasons an attempt ends with on Docker, besides the ones above: `unsupported_layout` (no PerchTail container in the project, or more than one), `env_not_writable` (the updater can't write `.env` or its state volume; nothing was stopped), `stop_failed` (PerchTail couldn't be stopped or set aside; it is started again as it was), `start_failed`, `not_ready` and `version_mismatch` (the new version, rolled back; `start_failed` as soon as the new container has exited for good, has been restarted by its restart policy or is restarting, without waiting for `PERCHTAIL_UPDATER_READY_TIMEOUT`), `rollback_not_ready` (the previous version didn't come back either: follow [Rolling back](upgrade.md#rolling-back)) and `interrupted` (the updater restarted after PerchTail was stopped and before the switch; PerchTail is started again as it was).

## Kubernetes

With `UPDATER_BACKEND=kubernetes`, the updater upgrades the Helm release of PerchTail's chart named by `UPDATER_HELM_RELEASE`, in its namespace. It runs in a pod of its own, with a ServiceAccount of its own; PerchTail's pod keeps no access to the Kubernetes API. Its image is `perchtail-updater-kubernetes`: the same updater with the `helm` binary (Helm 3.22.2), whose archive's SHA-256 is fixed in the image's build. It is installed with the `perchtail-updater` Helm chart (`charts/perchtail-updater`), a release of its own in PerchTail's namespace, which sets these variables, the token as a file, the Role below and a NetworkPolicy that lets only PerchTail's pods reach it; setting it up, GitOps and upgrading the updater are in [kubernetes.md](kubernetes.md#one-click-upgrade). The chart's `perchtail.release` is `UPDATER_HELM_RELEASE`, `gitops: true` is `UPDATER_GITOPS=true` and `readyTimeout` is `PERCHTAIL_UPDATER_READY_TIMEOUT`.

**Which installs it upgrades.** `install` in `GET /v1/status` says, and `POST /v1/upgrades` refuses with 409 before anything is downloaded, an install it can't upgrade:

- `gitops_managed`: `UPDATER_GITOPS=true`, or the release's Deployment carries Flux's labels (`helm.toolkit.fluxcd.io/name` or `helm.toolkit.fluxcd.io/namespace`). A GitOps tool would put back the version its repository names, on a database the new version has already migrated; upgrade through the repository instead.
- `not_helm_managed`: Helm knows no such release in the namespace, as with Argo CD, which renders the chart without a release, or `helm template | kubectl apply`.
- `unsupported_layout`: there isn't exactly one Deployment with the chart's labels (`app.kubernetes.io/name=perchtail`, `app.kubernetes.io/instance=<release>`), no revision of the release is deployed, or the release's values set `image.tag` to another version than the chart's. It is also the answer when `helm` or the Kubernetes API fails while the updater checks: `helm` missing at `UPDATER_HELM`, or a Role without a permission the check needs. The cause is in the updater's log, in the `error` of `updater.kubernetes_install`.

The same checks run again when the switch starts, before anything changes. `updater.kubernetes_install` (`reason`, `error`) is logged at WARN when an attempt is asked for, and at DEBUG for a `GET /v1/status`, which PerchTail repeats.

**The running version** is the `appVersion` of the release's deployed chart, which the Deployment's `app.kubernetes.io/version` label must name too, and the digest is the one the ready pod runs (its `imageID`). PerchTail can change neither.

**Preparing.** Besides the image's checks, the updater checks the release's chart (above) and keeps its package in its state volume, `charts/<attempt>.tgz` (mode 0600), with its SHA-256 in the attempt; packages of earlier attempts are removed.

**The switch.** The updater reads the package once and checks its SHA-256 again, writes those very bytes to a folder of its own under the temporary folder (0700, removed when the switch ends), so `helm` never reads the volume's file again after the check, saves the release's current revision and the digest PerchTail runs in the attempt, and runs, without a shell and with no other argument:

```bash
helm upgrade <release> <temporary folder>/chart.tgz -n <namespace> --reset-then-reuse-values --set image.digest=<verified digest> --set image.tag=<version>
```

The new chart's defaults and the release's own values are kept; only the image changes, pinned to its verified digest. The values are never written to a file or the log. `helm` runs with `HELM_CACHE_HOME`, `HELM_CONFIG_HOME` and `HELM_DATA_HOME` in a folder of the updater's own under the temporary folder (`/tmp` must be writable), with only `KUBERNETES_SERVICE_HOST`, `KUBERNETES_SERVICE_PORT` and `PATH` of the updater's environment; only the first line of an error it writes is logged, cut short. The updater doesn't use `--wait`: it follows the new pod itself through the API until `PERCHTAIL_UPDATER_READY_TIMEOUT`. The upgrade succeeds once the Deployment has been seen at its new generation and the pod of its current ReplicaSet, which runs the verified digest, is ready (its readiness probe is `/readyz`). As `image.digest` and `image.tag` are now among the release's values, a later `helm upgrade --reuse-values` by hand keeps that image: give the new digest or use `--reset-then-reuse-values` with it.

**Rolling back.** A new version is rolled back with `helm rollback <release> <saved revision> -n <namespace>` (a revision the release has, at most its newest), then the previous version's pod must be ready in time, running the digest that ran before the switch: as an install by tag gets its previous revision back by tag, the rollback counts only once the ready pod's `imageID` has that digest, and otherwise the attempt ends `failed` with `version_mismatch` (`updater.kubernetes_rollback_mismatch`). When the attempt's state holds no such digest, the rollback is done once a pod is ready, and `updater.rollback_digest_unknown` (WARN) says so. Its entrypoint restores the `pre-upgrade` backup before PerchTail starts, as on Docker. The reasons on Kubernetes, besides the ones above:

- `start_failed`, without waiting for the timeout, when the new pod's phase is `Failed`, a container of it has restarted, or one waits with `CrashLoopBackOff`, `ImagePullBackOff`, `ErrImagePull`, `InvalidImageName`, `CreateContainerConfigError` or `CreateContainerError`; also when `helm upgrade` fails (if it made no new revision, nothing changed and the attempt ends `failed`);
- `not_ready`: not ready in time, or the Deployment's progress deadline has passed; also, before anything is changed, when the digest PerchTail runs can't be read as the switch starts (no ready pod, or no `imageID`), as a rollback couldn't confirm it (`updater.switch_refused`);
- `version_mismatch`: the ready pod runs another digest, or the Deployment names another version; after a rollback, the previous version's pod runs another digest than before the switch (the attempt then ends `failed`);
- `rollback_not_ready`: `helm rollback` failed, or the previous version wasn't ready in time either (follow [Rolling back](upgrade.md#rolling-back));
- `interrupted`: the updater restarted during the switch. If the release has no new revision, nothing changed and the attempt ends `failed`; if a revision was left pending (`pending-upgrade`), it is rolled back and the attempt ends `rolled_back`. A new revision of the version asked for is checked as usual, and a rollback under way is done again.

**When the updater is stopped during a switch** (SIGTERM, as in a `kubectl drain`, an eviction or an upgrade of the updater itself), it starts no rollback and records no end: the attempt stays in the state it had reached, and the updater's next start finishes it as above, from the release's history. On Docker likewise, a `docker stop` of the updater during a switch leaves the attempt for its next start, which finishes it from what the Docker Engine shows. `updater.attempt_left_for_resume` (`attempt_id`) says so in the log.

The readiness timeout and the chart's startup probe must leave time for the new version's migrations and, after a rollback, for the restore of the backup.

### The updater's Role

The updater needs a Role in the release's namespace, bound to its ServiceAccount (the chart makes exactly this one), for what `helm upgrade` and `helm rollback` change (Helm keeps each revision in a Secret `sh.helm.release.v1.<release>.v<N>`) and to follow the pods:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: perchtail-updater
  namespace: <namespace>
rules:
  # Helm's revisions, and the chart's Secret of the encryption key when the
  # values hold it.
  - apiGroups: [""]
    resources: ["secrets"]
    verbs: ["get", "list", "create", "update", "patch", "delete"]
  # PerchTail's Deployment: Kubernetes can't restrict list, watch and create by name.
  - apiGroups: ["apps"]
    resources: ["deployments"]
    verbs: ["list", "watch", "create"]
  - apiGroups: ["apps"]
    resources: ["deployments"]
    resourceNames: ["<PerchTail's Deployment>"]
    verbs: ["get", "update", "patch", "delete"]
  - apiGroups: [""]
    resources: ["services"]
    verbs: ["get", "create", "update", "patch", "delete"]
  # The chart keeps its claim (resource-policy: keep): never deleted.
  - apiGroups: [""]
    resources: ["persistentvolumeclaims"]
    verbs: ["get", "create", "update", "patch"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["ingresses", "networkpolicies"]
    verbs: ["get", "create", "update", "patch", "delete"]
  - apiGroups: ["apps"]
    resources: ["replicasets"]
    verbs: ["get", "list", "watch"]
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "watch"]
  - apiGroups: [""]
    resources: ["events"]
    verbs: ["list"]
```

What it can't do: `pods/exec`, `pods/log`, `attach`, `portforward` and `ephemeralcontainers`, create or delete pods directly, anything with Jobs, CronJobs, DaemonSets, StatefulSets, ConfigMaps, ServiceAccounts or the TokenRequest API (`serviceaccounts/token`), change its own Deployment, delete claims, change its own Role or RoleBinding, or touch anything in another namespace or at cluster level.

What it can do in practice, all inside the table: create Deployments with any pod spec, so pods, with any ServiceAccount of the namespace (its own, whose token is mounted, among them); create, change and delete Services (a `NodePort` among them), Ingresses and NetworkPolicies (its own among them); create and change claims, but not delete them; read and change PerchTail's Deployment; read, create, change and delete every Secret of the namespace; and get a long-lived token of any ServiceAccount of the namespace, through a Secret of type `kubernetes.io/service-account-token`. It is what [a compromised updater can do](#what-a-compromised-updater-can-do), and the reason to give PerchTail a namespace of its own. Helm's API discovery is open to every authenticated account through the `system:discovery` ClusterRole.

### What a compromised updater can do

Whoever controls the updater, or its ServiceAccount's token, can read every Secret of the namespace, `CREDENTIAL_ENCRYPTION_KEY` and the database's URL among them, and change PerchTail's Deployment, so run any image with PerchTail's volume and Secrets: in practice, PerchTail and its data, within that namespace. On Docker, the socket the updater holds is root on the host. To keep it to that:

- give PerchTail a namespace of its own, with nothing else in it;
- label the namespace for the `restricted` Pod Security Standard;
- let only PerchTail's pod reach the updater (a NetworkPolicy), and publish no Service of it outside the cluster;
- mount the ServiceAccount's token only in the updater's pod;
- protect the updater's volume and its backups as the token: whoever writes in it can't make the updater install anything ([The state file](#the-state-file)), but can stop its upgrades until the state is reset.

The updater logs, on top of the attempt's states: `updater.helm` (the `helm` version, at startup), `updater.helm_unavailable` (`error`, at startup, when `helm` can't be run), `updater.chart_verified` (`version`, `sha256`, `key`), `updater.chart_changed` (`error`, the package no longer has the SHA-256 verified at preparation; nothing is installed), `updater.chart_copy` (`error`, the checked package couldn't be copied for `helm`; nothing is installed), `updater.switch_refused` (WARN, `reason` `current digest unreadable`: the digest PerchTail runs can't be read when the switch starts, and the attempt ends `failed` with `not_ready` before anything is changed), `updater.helm_history` (`error`, the release's history can't be read), `updater.helm_not_deployed` (the release's newest revision isn't deployed when the switch starts), `updater.helm_upgrade` (`error`, `helm upgrade` failed), `updater.helm_upgraded` (`previous_revision`), `updater.helm_rollback` (`error`, `helm rollback` failed), `updater.helm_rolled_back` (`revision`), `updater.kubernetes_switched` (`digest`), `updater.kubernetes_not_ready` (`reason`), `updater.kubernetes_rollback_not_ready` (the previous version wasn't ready in time after the rollback), `updater.kubernetes_rollback_mismatch` (`digest`, the previous version's pod runs another digest), `updater.rollback_digest_unknown` (`revision`), `updater.state_reset_rollback` (`pending_revision`, `revision`) and `updater.state_reset_rollback_done` (`state`, `reason`), `updater.state_reset_pending_rollback` (WARN, `pending_revision` and, when Helm's history names it, `target_revision`: a rollback left pending, not rolled back after a reset), `updater.kubernetes_stopped` (`reason`, the updater stopped before a rollback) and `updater.kubernetes_install` (`reason` and `error`, when an install can't be upgraded).
