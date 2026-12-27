"""The release keys and the check of a release's signed image manifest.

Each release publishes `perchtail-image.json` (`{version, image, digest}`)
and `perchtail-image.json.sig`, its Ed25519 signature with the release key
that also signs the agents' SHA256SUMS (.github/workflows/release.yml, job
`image-manifest`). The keys here are copies of the agent's
(agent/internal/agent/upgrade_signing_key.pub and its reserve); a test keeps
them equal.

`verify_image_manifest(version)` downloads both files from the release's
fixed address, and returns the image digest and the name of the key that
signed it ("primary" or "reserve") only when:

- the signature verifies with one of the keys;
- the manifest has exactly `version`, `image` and `digest`;
- `version` is the one asked for, so an older release's manifest can't be
  passed off as this one's;
- `image` is PerchTail's image and `digest` is `sha256:` and 64 hex digits.

Redirects are followed only to GitHub's release asset hosts, over HTTPS, and
each file is read only up to a size limit. Anything else raises
ManifestError, whose message names the reason and never a URL with
credentials in it."""

import json
import re
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

REPOSITORY = "quaresma870/perchtail"
IMAGE = "ghcr.io/quaresma870/perchtail"
DOWNLOAD_BASE = f"https://github.com/{REPOSITORY}/releases/download"
MANIFEST_NAME = "perchtail-image.json"
SIGNATURE_NAME = f"{MANIFEST_NAME}.sig"
# Where github.com sends a release asset download.
REDIRECT_HOSTS = frozenset(
    {"objects.githubusercontent.com", "release-assets.githubusercontent.com"}
)
MAX_REDIRECTS = 3
MAX_MANIFEST_BYTES = 64 * 1024
MAX_SIGNATURE_BYTES = 4 * 1024
TIMEOUT_SECONDS = 10.0

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-(?:beta|rc)\.\d+)?")
_MANIFEST_FIELDS = frozenset({"version", "image", "digest"})

# The release keys, in the order they are tried. The primary signs releases;
# the reserve takes over if the primary is ever retired.
RELEASE_KEYS: tuple[tuple[str, str], ...] = (
    (
        "primary",
        "-----BEGIN PUBLIC KEY-----\n"
        "MCowBQYDK2VwAyEAusR6ERm0zt7dha2V5CF0sUi52QysrzLk/Xpwe6RJ/8k=\n"
        "-----END PUBLIC KEY-----\n",
    ),
    (
        "reserve",
        "-----BEGIN PUBLIC KEY-----\n"
        "MCowBQYDK2VwAyEAf1InaZEGDUvoSYClIrzTnalwe+pw7VlTJfZBh26RduM=\n"
        "-----END PUBLIC KEY-----\n",
    ),
)


class ManifestError(Exception):
    """The release's image manifest couldn't be verified."""


def _load_keys(keys: tuple[tuple[str, str], ...]) -> list[tuple[str, Ed25519PublicKey]]:
    loaded = []
    for name, pem in keys:
        key = load_pem_public_key(pem.encode("ascii"))
        if not isinstance(key, Ed25519PublicKey):
            raise ManifestError(f"the {name} release key is not an Ed25519 key")
        loaded.append((name, key))
    return loaded


def check_manifest(
    version: str,
    manifest: bytes,
    signature: bytes,
    keys: tuple[tuple[str, str], ...] | None = None,
) -> tuple[str, str]:
    """(digest, key name) when `manifest` is `version`'s signed image
    manifest; ManifestError otherwise. Nothing is downloaded. `keys`
    defaults to RELEASE_KEYS."""
    if len(signature) != 64:
        raise ManifestError("the signature is not an Ed25519 signature")
    for name, key in _load_keys(RELEASE_KEYS if keys is None else keys):
        try:
            key.verify(signature, manifest)
        except InvalidSignature:
            continue
        return _parse_manifest(version, manifest), name
    raise ManifestError("the signature doesn't verify with a PerchTail release key")


def _parse_manifest(version: str, manifest: bytes) -> str:
    try:
        data = json.loads(manifest.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("the manifest is not JSON") from exc
    if not isinstance(data, dict) or set(data) != _MANIFEST_FIELDS:
        raise ManifestError("the manifest must have exactly version, image and digest")
    if not all(isinstance(value, str) for value in data.values()):
        raise ManifestError("the manifest's fields must be strings")
    if data["version"] != version:
        raise ManifestError("the manifest is for another version")
    if data["image"] != IMAGE:
        raise ManifestError("the manifest names another image")
    if not _DIGEST.fullmatch(data["digest"]):
        raise ManifestError("the manifest's digest is malformed")
    return data["digest"]


def _allowed(url: httpx.URL, first: bool) -> bool:
    if url.scheme != "https":
        return False
    return url.host == "github.com" if first else url.host in REDIRECT_HOSTS


def _download(client: httpx.Client, url: str, limit: int) -> bytes:
    """GETs `url`, following up to MAX_REDIRECTS redirects to the release
    asset hosts only, and reads at most `limit` bytes."""
    target = httpx.URL(url)
    for hop in range(MAX_REDIRECTS + 1):
        if not _allowed(target, first=hop == 0):
            raise ManifestError(f"redirected to an unexpected host: {target.host[:80]}")
        with client.stream("GET", target) as response:
            if response.is_redirect:
                location = response.headers.get("Location", "")
                target = target.join(location)
                continue
            if response.status_code != 200:
                raise ManifestError(
                    f"{urlsplit(url).path.rsplit('/', 1)[-1]}: answered {response.status_code}"
                )
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > limit:
                    raise ManifestError(f"{urlsplit(url).path.rsplit('/', 1)[-1]} is too large")
            return bytes(body)
    raise ManifestError("too many redirects")


def verify_image_manifest(
    version: str, transport: httpx.BaseTransport | None = None
) -> tuple[str, str]:
    """Downloads `version`'s image manifest and its signature from the
    release and checks them (module docstring). Returns (digest, key name);
    raises ManifestError. `transport` is for tests."""
    if not _VERSION.fullmatch(version):
        raise ManifestError("not a PerchTail version")
    base = f"{DOWNLOAD_BASE}/v{version}"
    try:
        with httpx.Client(
            timeout=TIMEOUT_SECONDS,
            trust_env=True,
            transport=transport,
            follow_redirects=False,
            headers={"User-Agent": "PerchTail"},
        ) as client:
            manifest = _download(client, f"{base}/{MANIFEST_NAME}", MAX_MANIFEST_BYTES)
            signature = _download(client, f"{base}/{SIGNATURE_NAME}", MAX_SIGNATURE_BYTES)
    except httpx.HTTPError as exc:
        raise ManifestError(f"download failed: {type(exc).__name__}") from exc
    return check_manifest(version, manifest, signature)
