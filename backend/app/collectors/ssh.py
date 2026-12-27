import base64
import hashlib
import io
import os
import posixpath
import secrets
import socket
import stat as stat_module
import threading
import time
from collections import deque
from contextlib import contextmanager, suppress
from pathlib import Path

import paramiko
from paramiko.sftp import (
    CMD_CLOSE,
    CMD_DATA,
    CMD_HANDLE,
    CMD_NAME,
    CMD_OPENDIR,
    CMD_READ,
    CMD_READDIR,
    CMD_STATUS,
    SFTPError,
    int64,
)
from paramiko.sftp_attr import SFTPAttributes

from app import fetch_control
from app.collectors import base as collector_base
from app.collectors.base import (
    DirEntry,
    DirListing,
    LinkTargetHiddenError,
    PathChangedDuringReadError,
    PathOutsideBaseError,
    TargetCheck,
    refuse_directory,
    require_target,
)
from app.collectors.ranged import check_length, check_size
from app.config import get_settings
from app.crypto import decrypt_credential
from app.logging_config import get_logger
from app.models import Rule, Source
from app.rules import is_dir_visible, is_linked_entry_visible
from app.scratch import scratch_temp_dir

# Follows links inside the base path, checking the rules on their target
# (collectors/errors.py passes it a target_check).
FOLLOWS_LINKS = True
# open_ranged reads a .zip in place (collectors/ranged.py).
RANGED_READS = True

__all__ = [
    "DirEntry",
    "FOLLOWS_LINKS",
    "PathOutsideBaseError",
    "TrustOnFirstUsePolicy",
    "fetch_file",
    "fingerprint",
    "load_private_key",
    "list_directory",
    "local_copy",
    "open_ranged",
]

logger = get_logger(__name__)

# Guards load_host_keys()/save_host_keys() against the shared known_hosts
# file being read and rewritten concurrently by two connections from
# FastAPI's thread pool at once (paramiko's HostKeys I/O isn't itself
# thread-safe) -- see _connect()'s docstring for why this file exists at
# all.
_host_keys_lock = threading.Lock()


def host_keys_lock() -> threading.Lock:
    """The lock above, for other code that rewrites known_hosts
    (app/source_pins.py)."""
    return _host_keys_lock


def host_key_name(host: str, port: int | None) -> str:
    """How paramiko names a host in known_hosts."""
    port = port or 22
    return host if port == 22 else f"[{host}]:{port}"


# Keeps NAT and firewalls from dropping a connection during a long transfer.
KEEPALIVE_SECONDS = 30
# A connection the server drops before its banner is tried once more, after
# a short random pause (see _dropped_before_banner).
CONNECT_ATTEMPTS = 2
RETRY_PAUSE_SECONDS = (0.5, 1.5)
_jitter = secrets.SystemRandom()

# What one SFTP read request asks for, and how many such blocks _SFTPReader
# keeps at once: 4 MiB. A block counts from the moment it is asked for until
# it is handed to the caller, so one that arrived but waits for an earlier one
# still holds its place. The SSH channel's own window (2 MiB) bounds only what
# arrived and wasn't taken off the channel yet, not what was taken off it and
# waits its turn.
SFTP_BLOCK_BYTES = 32 * 1024
SFTP_WINDOW_BLOCKS = 128
# The window is refilled this many blocks at a time (1 MiB): a request sent
# after every block slows a read down on a link with latency, and what is left
# in the window meanwhile (3 MiB) is still more than the channel lets through.
SFTP_REFILL_BLOCKS = 32


def fingerprint(key: paramiko.PKey) -> str:
    """OpenSSH-style SHA256 fingerprint, the form `ssh-keygen -lf` prints,
    so an operator can compare a logged pin against the server's own key."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class TrustOnFirstUsePolicy(paramiko.MissingHostKeyPolicy):
    """Pins a host's key the first time PerchTail connects to it (OpenSSH's
    `StrictHostKeyChecking=accept-new`). Only ever consulted for a host with
    no key on file at all: a host whose pinned key changes fails with
    paramiko's BadHostKeyException before any policy runs. Unlike
    paramiko.AutoAddPolicy, every pin is logged with its fingerprint, so
    there's a record of which key was trusted and when. Set
    SSH_HOST_KEY_POLICY=strict to refuse unknown hosts instead."""

    def __init__(self) -> None:
        # What this connection pinned, for _connect to write to known_hosts.
        self.pinned: list[tuple[str, paramiko.PKey]] = []

    def missing_host_key(self, client, hostname, key):
        client.get_host_keys().add(hostname, key.get_name(), key)
        self.pinned.append((hostname, key))
        logger.warning(
            "ssh.host_key_pinned",
            host=hostname,
            key_type=key.get_name(),
            fingerprint=fingerprint(key),
        )


# Tried in order; RSA last since it's the least likely to be what someone
# generating a new key today (ssh-keygen's default is ed25519) pastes in.
_KEY_CLASSES: tuple[type[paramiko.PKey], ...] = (
    paramiko.Ed25519Key,
    paramiko.ECDSAKey,
    paramiko.RSAKey,
)


ENCRYPTED_PRIVATE_KEY_DETAIL = (
    "Encrypted SSH private keys aren't supported; provide the key without a passphrase"
)


class PrivateKeyError(ValueError):
    """The saved private key can't be loaded. collectors/errors.py answers it
    with the connector's neutral credential error, never a 500."""


class EncryptedPrivateKeyError(PrivateKeyError):
    """The key is protected by a passphrase."""


def load_private_key(key_text: str) -> paramiko.PKey:
    """Parses a pasted ed25519, ECDSA or RSA private key, in either OpenSSH or
    PEM format. Passphrase-protected keys aren't supported -- there's nowhere
    to store a passphrase, and storing it next to the key would add nothing.
    Saving a source refuses them up front (`is_encrypted_private_key`)."""
    for key_class in _KEY_CLASSES:
        try:
            return key_class.from_private_key(io.StringIO(key_text))
        except paramiko.PasswordRequiredException as exc:
            raise EncryptedPrivateKeyError(ENCRYPTED_PRIVATE_KEY_DETAIL) from exc
        # A malformed key can fail in many ways: try the next key type.
        except Exception:  # noqa: BLE001  # nosec B112
            continue
    raise PrivateKeyError("not a supported SSH private key (expected ed25519, ECDSA or RSA)")


def is_encrypted_private_key(key_text: str) -> bool:
    try:
        load_private_key(key_text)
    except EncryptedPrivateKeyError:
        return True
    except PrivateKeyError:
        return False
    return False


def _missing_host_key_policy() -> paramiko.MissingHostKeyPolicy:
    if get_settings().ssh_host_key_policy == "strict":
        return paramiko.RejectPolicy()
    return TrustOnFirstUsePolicy()


# Offered by paramiko by default but never negotiated: CBC ciphers (3DES
# included) and SHA-1 and MD5 MACs. Every OpenSSH since 6.2 (2013), and
# Windows' OpenSSH, offers CTR or GCM ciphers and SHA-2 MACs; paramiko no
# longer offers SHA-1 host key signatures or key exchanges at all.
DISABLED_ALGORITHMS = {
    "ciphers": ["aes128-cbc", "aes192-cbc", "aes256-cbc", "3des-cbc"],
    "macs": ["hmac-sha1", "hmac-sha1-96", "hmac-md5", "hmac-md5-96"],
}


def _connect(source: Source) -> paramiko.SSHClient:
    """A fresh connection per call — nothing is kept open across requests,
    matching the project's fetch-on-open model. credential_ref decrypts to a JSON blob with
    `username` plus either `private_key` or `password` (see docs/source-
    setup.md for what to configure on the source server side).

    Host keys are persisted across connections in a shared known_hosts file
    (ssh_known_hosts_path) rather than trusted fresh every single time.
    The missing-host-key policy (TrustOnFirstUsePolicy, or RejectPolicy in
    strict mode) only decides what happens for a host paramiko has *never*
    seen at all — paramiko itself, independent of policy,
    already raises BadHostKeyException if a host key it *has* on file
    doesn't match what the server just presented. Without ever loading or
    saving that file, every connection looked "never seen" and silently
    trusted whatever key showed up, every time."""
    collector_base.require_credential(source)
    creds = decrypt_credential(source.credential_ref)

    policy = _missing_host_key_policy()

    read_timeout = get_settings().remote_read_timeout_seconds
    connect_kwargs: dict = {
        "username": creds["username"],
        "timeout": 10,
        # A server that accepts TCP and then goes quiet.
        "banner_timeout": read_timeout,
        "auth_timeout": read_timeout,
        "channel_timeout": read_timeout,
        "disabled_algorithms": DISABLED_ALGORITHMS,
    }
    if "private_key" in creds:
        connect_kwargs["pkey"] = load_private_key(creds["private_key"])
    elif "password" in creds:
        connect_kwargs["password"] = creds["password"]
    else:
        raise ValueError("SSH credential must include private_key or password")

    known_hosts_path = Path(get_settings().ssh_known_hosts_path)
    known_hosts_path.parent.mkdir(parents=True, exist_ok=True)

    # Lock only guards the file read/write, not the network round-trip in
    # connect() below -- holding it across a potentially slow SSH handshake
    # would serialize every concurrent connection in the app onto one
    # source at a time, even to unrelated hosts. What was loaded here is
    # never written back: only a key this connection pinned is added, to
    # the file as it is then (_save_pinned_host_keys), so a pin removed
    # meanwhile (app/source_pins.py) stays removed.
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(policy)
        with _host_keys_lock:
            if known_hosts_path.exists():
                client.load_host_keys(str(known_hosts_path))
        started = time.monotonic()
        try:
            # If the host's key already differs from what's on file, this
            # raises paramiko.ssh_exception.BadHostKeyException -- that's the
            # intended MITM-detection outcome, so it propagates to the caller
            # like any other connection failure, never retried.
            client.connect(source.host, port=source.port or 22, **connect_kwargs)
            transport = client.get_transport()
            if transport is not None:
                transport.set_keepalive(KEEPALIVE_SECONDS)
                # Read requests are small and sent several in a row: none of
                # them should wait for the one before to be acknowledged. On
                # a connection already gone, the first use of it says so.
                with suppress(OSError):
                    transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if isinstance(policy, TrustOnFirstUsePolicy) and policy.pinned:
                _save_pinned_host_keys(known_hosts_path, policy.pinned)
            return client
        except Exception as exc:
            # paramiko leaves a failed client's transport running: one that
            # got past the banner would hold an unauthenticated connection
            # on the server (counted by sshd's MaxStartups) until its
            # LoginGraceTime.
            client.close()
            if attempt == CONNECT_ATTEMPTS or not _dropped_before_banner(exc):
                raise
            logger.info(
                "ssh.connect_retried",
                source_id=source.id,
                error=str(exc),
                cause=type(exc.__context__).__name__,
                seconds=round(time.monotonic() - started, 3),
            )
            time.sleep(_jitter.uniform(*RETRY_PAUSE_SECONDS))
    raise AssertionError("unreachable")  # pragma: no cover


def _dropped_before_banner(exc: BaseException) -> bool:
    """The server closed or reset the connection before sending its SSH
    banner: nothing was negotiated and no credential was sent. sshd does
    this to a new connection over MaxStartups or from a source under a
    PerSourcePenalties penalty, and it often works a moment later. A banner
    that doesn't come in time isn't one of these."""
    return (
        type(exc) is paramiko.SSHException
        and str(exc).startswith("Error reading SSH protocol banner")
        and not isinstance(exc.__context__, socket.timeout)
    )


def _save_pinned_host_keys(path: Path, pinned: list[tuple[str, paramiko.PKey]]) -> None:
    """Adds the keys a connection pinned to known_hosts, reloaded under the
    lock: the rest of the file is kept as it is now, not as the connection
    loaded it."""
    with _host_keys_lock:
        keys = paramiko.HostKeys()
        if path.exists():
            keys.load(str(path))
        for hostname, key in pinned:
            keys.add(hostname, key.get_name(), key)
        keys.save(str(path))
        os.chmod(path, 0o600)  # which hosts are trusted


def _open_sftp(client: paramiko.SSHClient) -> paramiko.SFTPClient:
    """An SFTP session whose reads fail after REMOTE_READ_TIMEOUT_SECONDS of
    silence, instead of blocking the thread forever."""
    sftp = client.open_sftp()
    sftp.get_channel().settimeout(get_settings().remote_read_timeout_seconds)
    return sftp


def _close_sftp(sftp: paramiko.SFTPClient) -> None:
    """Closes the SFTP session. On a connection that is already gone, paramiko
    raises EOFError or OSError here: there is nothing left to close, and it
    would hide the error of the read or listing that found out."""
    with suppress(EOFError, OSError):
        sftp.close()


@contextmanager
def _open_file(sftp: paramiko.SFTPClient, remote_path: str):
    """The remote file open for reading, closed when the block ends.

    When the block fails, nothing is sent nor waited for: a source that
    stopped answering would make the close wait for a second timeout, and
    after a timeout in the middle of a packet the close would read the rest
    of that packet as an answer and raise an error of its own in place of
    the one that ended the block. Every caller closes the SFTP session next,
    and the server closes the handle with it. The file is only marked closed,
    so paramiko's `SFTPFile.__del__` doesn't send that close later either."""
    remote = sftp.open(remote_path, "rb")
    try:
        yield remote
    except BaseException:  # a cancel and a generator closed early too
        remote._closed = True
        raise
    remote.close()


def _is_within(path: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root if root == "/" else root + "/")


def _relative_to_root(real: str, root: str) -> str:
    """Where `real` (inside `root`, both as the server resolved them) is,
    relative to `root`; "" for the root itself."""
    if real == root:
        return ""
    prefix = root if root.endswith("/") else root + "/"
    return real[len(prefix) :]


def _resolve_contained(
    sftp: paramiko.SFTPClient,
    source: Source,
    relative_path: str,
    target_check: TargetCheck = None,
) -> str:
    """Resolves `relative_path` on the server (SSH_FXP_REALPATH, which
    follows symlinks) and returns the real path, refusing anything that
    ends up outside the resolved base path. Without this, a symlink inside
    the base path (`escape -> /etc`) would let anyone with `view` on the
    source read whatever the SSH account can read -- the base path and the
    rules only ever saw the link's name. When a link leads somewhere else
    inside the base path, `target_check` must allow where it leads
    (collectors.base.require_target), so a link can't reach a file the
    rules hide either. The caller must then use the returned real path, not
    the joined one, so a path that already is a link can't be swapped for
    another between this check and the read.

    That alone doesn't stop a component of the real path (the file, or a
    folder above it) from being replaced by a link after this check: the
    server would follow it when the path is opened. So every read checks
    afterwards that what it opened is still what was checked
    (_require_opened_is_checked), and every listing that the folder hasn't
    changed (list_directory). SFTP v3 gives neither an inode nor a way to
    open without following a link, so those checks narrow the window and
    catch a swap that changes the owner, the permissions, the kind, the
    modification time or the real path; they don't close it: a swap to a
    file with the same attributes, swapped back before the checks run,
    goes unseen. The push agent opens by descriptor and has no such
    window."""
    real, real_relative = _resolve_real(sftp, source, relative_path)
    require_target(relative_path, real_relative, target_check)
    return real


def _resolve_real(sftp: paramiko.SFTPClient, source: Source, relative_path: str) -> tuple[str, str]:
    """The real path of `relative_path` on the server and where it is
    relative to the base path, refusing one outside the base path
    (_resolve_contained)."""
    root = sftp.normalize(source.base_path)
    joined = posixpath.join(source.base_path, relative_path) if relative_path else source.base_path
    try:
        real = sftp.normalize(joined)
    except OSError as exc:
        raise FileNotFoundError(relative_path) from exc
    if not _is_within(real, root):
        logger.warning(
            "ssh.path_outside_base",
            source_id=source.id,
            path=relative_path,
        )
        raise LinkTargetHiddenError(relative_path)
    return real, _relative_to_root(real, root)


def _resolve_file(
    sftp: paramiko.SFTPClient,
    source: Source,
    relative_path: str,
    target_check: TargetCheck = None,
) -> tuple[str, paramiko.SFTPAttributes]:
    """_resolve_contained for a read, with the real path's attributes: a
    folder, or a link to one, is refused before it is opened
    (collectors.base.refuse_directory), with the rules checked on a link's
    target as a folder. SFTP opens a folder without complaint and only
    fails reading it. When the target can't be stat'ed (a dangling link),
    the rules are checked on it before the error goes out, so a link to a
    hidden path is still refused as one.

    The attributes are those of the file the rules were checked on: the
    read compares the handle it opens with them
    (_require_opened_is_checked), which narrows the window between this
    check and the open but doesn't close it (_resolve_contained)."""
    real, real_relative = _resolve_real(sftp, source, relative_path)
    try:
        attributes = sftp.stat(real)
    except OSError:
        require_target(relative_path, real_relative, target_check)
        raise
    if stat_module.S_ISDIR(attributes.st_mode or 0):
        refuse_directory(relative_path, real_relative, target_check)
    require_target(relative_path, real_relative, target_check)
    return real, attributes


def _same_object(earlier: SFTPAttributes, later: SFTPAttributes) -> bool:
    """Whether `later` can be the same file or folder as `earlier`, stat'ed
    after it: the same kind, owner, group and permissions, and a
    modification time that didn't go back. The size isn't compared: a log
    grows, and one truncated or rotated in place is read to its end."""
    if not _same_kind_owner_mode(earlier, later):
        return False
    earlier_mtime = getattr(earlier, "st_mtime", None)
    later_mtime = getattr(later, "st_mtime", None)
    if earlier_mtime is None or later_mtime is None:
        return earlier_mtime == later_mtime
    return later_mtime >= earlier_mtime


def _path_changed(source: Source, relative_path: str) -> PathChangedDuringReadError:
    """The refusal of a path that is no longer what the rules were checked
    on: the same 404 as a path that isn't there, audited as
    `changed_during_read`. The log names the path asked for, never what it
    led to."""
    logger.warning("ssh.path_changed_during_read", source_id=source.id, path=relative_path)
    return PathChangedDuringReadError(relative_path)


def _require_opened_is_checked(
    sftp: paramiko.SFTPClient,
    source: Source,
    relative_path: str,
    real: str,
    checked: SFTPAttributes,
    remote: paramiko.SFTPFile,
) -> None:
    """Refuses a read whose open handle may not be the file the rules were
    checked on (`real`, stat'ed as `checked` by _resolve_file): the
    handle's fstat must match `checked` (_same_object), the path asked for
    must still resolve to `real`, and `real` stat'ed now must match the
    handle's fstat. Run after the open, before anything read is used, and
    again once the read is over. Any difference, or an error asking, is a
    PathChangedDuringReadError (ssh.path_changed_during_read). It narrows the
    window rather than closing it (_resolve_contained)."""
    try:
        opened = remote.stat()
        same = _same_object(checked, opened)
        if same:
            again, _ = _resolve_real(sftp, source, relative_path)
            same = again == real and _same_object(opened, sftp.stat(real))
    except OSError:  # LinkTargetHiddenError included
        same = False
    if not same:
        raise _path_changed(source, relative_path)


def _list_attributes(sftp: paramiko.SFTPClient, path: str) -> tuple[list[SFTPAttributes], int]:
    """The entries of the folder `path`, as paramiko's `listdir_attr` reads
    them, and how many were left out because their name isn't valid UTF-8.

    `listdir_attr` decodes every name strictly and raises UnicodeDecodeError
    on the first one that isn't UTF-8, so one such name would leave the whole
    folder unlisted. PerchTail's paths are text, and paramiko encodes them as
    UTF-8, so such an entry could never be asked for again: it is skipped.
    The handle is closed however the listing ends."""
    t, msg = sftp._request(CMD_OPENDIR, sftp._adjust_cwd(path))
    if t != CMD_HANDLE:
        raise SFTPError("Expected handle")
    handle = msg.get_binary()
    entries: list[SFTPAttributes] = []
    skipped = 0
    try:
        while True:
            try:
                t, msg = sftp._request(CMD_READDIR, handle)
            except EOFError:
                break  # done with the handle
            if t != CMD_NAME:
                raise SFTPError("Expected name response")
            for _ in range(msg.get_int()):
                raw_name = msg.get_string()
                longname = msg.get_string().decode("utf-8", errors="replace")
                try:
                    filename = raw_name.decode("utf-8")
                except UnicodeDecodeError:
                    filename = None
                # The attributes follow each name: read them even for a
                # skipped one, so the next entry starts where it should.
                attr = SFTPAttributes._from_msg(msg, filename, longname)
                if filename is None:
                    skipped += 1
                elif filename not in (".", ".."):
                    entries.append(attr)
    except BaseException:
        # Close it on the way out without hiding why the listing failed.
        with suppress(Exception):
            sftp._request(CMD_CLOSE, handle)
        raise
    sftp._request(CMD_CLOSE, handle)
    return entries, skipped


# How many times a folder is listed, at most, while only its modification
# time changes (an entry created, removed or renamed while it was read).
FOLDER_LISTING_ATTEMPTS = 3


def _folder_after_listing(
    sftp: paramiko.SFTPClient,
    source: Source,
    relative_path: str,
    real: str,
    before: SFTPAttributes,
) -> SFTPAttributes | None:
    """Checks a folder once it was listed: the path asked for must still
    resolve to `real`, and `real` stat'ed now must have the kind, owner,
    group and permissions it had (`before`) when it was read. Any of those
    different, or an error asking, is a PathChangedDuringReadError
    (ssh.path_changed_during_read). Returns None when the folder is
    unchanged, modification time included, and its new stat when only the
    modification time changed, so the caller lists it again."""
    try:
        again, _ = _resolve_real(sftp, source, relative_path)
        after = sftp.stat(real) if again == real else None
    except OSError:  # LinkTargetHiddenError included
        after = None
    if after is None or not _same_kind_owner_mode(before, after):
        raise _path_changed(source, relative_path)
    if getattr(after, "st_mtime", None) == getattr(before, "st_mtime", None):
        return None
    return after


def _same_kind_owner_mode(earlier: SFTPAttributes, later: SFTPAttributes) -> bool:
    """The same kind, permissions, owner and group."""
    earlier_mode = earlier.st_mode or 0
    later_mode = later.st_mode or 0
    if stat_module.S_IFMT(earlier_mode) != stat_module.S_IFMT(later_mode):
        return False
    if stat_module.S_IMODE(earlier_mode) != stat_module.S_IMODE(later_mode):
        return False
    return all(
        getattr(earlier, name, None) == getattr(later, name, None) for name in ("st_uid", "st_gid")
    )


def _list_unchanged_folder(
    sftp: paramiko.SFTPClient, source: Source, relative_path: str, real: str
) -> tuple[list[SFTPAttributes], int]:
    """The listing of the folder `real` (_list_attributes) during which it
    didn't change (_folder_after_listing). A folder whose only change is
    its modification time is listed again, up to FOLDER_LISTING_ATTEMPTS
    listings in all, and refused (PathChangedDuringReadError) if it keeps
    changing; the listing returned is the last one, which passed every
    check. Any other change is refused at once."""
    before = sftp.stat(real)
    for _ in range(FOLDER_LISTING_ATTEMPTS):
        listing = _list_attributes(sftp, real)
        changed = _folder_after_listing(sftp, source, relative_path, real, before)
        if changed is None:
            return listing
        before = changed
    raise _path_changed(source, relative_path)


def list_directory(source: Source, rules: list[Rule], relative_path: str = "") -> list[DirEntry]:
    """Live directory listing filtered through the rule engine. Directories
    are always listed (never filtered by the rule chain) so the tree stays
    navigable toward deeper matches like `**/*.log` — only files are subject
    to the rules' visibility filtering.

    Symlinks are resolved on the server: one that points outside the base
    path is left out of the listing entirely, and one that points inside it
    is shown as whatever it points to (file or directory), only when the
    rules show both its own path and where it leads (DirEntry.target).

    The folder is stat'ed before it is read and, once read, the path asked
    for must still resolve to the same real path and the folder's kind,
    owner, group and permissions be unchanged, or the listing is refused
    (PathChangedDuringReadError, ssh.path_changed_during_read). A folder
    whose modification time alone changed (an entry created, removed or
    renamed meanwhile) is listed again, up to FOLDER_LISTING_ATTEMPTS
    listings, and refused if it keeps changing (_list_unchanged_folder).
    SFTP v3 has no fstat of a folder nor an inode, so this narrows the
    window between the rules' check and the read rather than closing it
    (_resolve_contained)."""
    client = _connect(source)
    try:
        sftp = _open_sftp(client)
        try:
            root = sftp.normalize(source.base_path)
            remote_path = _resolve_contained(
                sftp,
                source,
                relative_path,
                lambda real: is_dir_visible(real, rules, case_insensitive=False),
            )
            real_dir = _relative_to_root(remote_path, root)
            entries = DirListing()
            if real_dir != relative_path:
                entries.real_dir = real_dir
            attributes, skipped = _list_unchanged_folder(sftp, source, relative_path, remote_path)
            if skipped:
                logger.info(
                    "ssh.listing_names_skipped",
                    source_id=source.id,
                    path=relative_path,
                    count=skipped,
                )
            for attr in attributes:
                child_path = f"{relative_path}/{attr.filename}" if relative_path else attr.filename
                mode = attr.st_mode or 0
                size = attr.st_size or 0
                mtime = getattr(attr, "st_mtime", None)
                # The folder's real path, so a recursive walk can tell a
                # link that loops back up.
                real_key = posixpath.join(remote_path, attr.filename)
                if stat_module.S_ISLNK(mode):
                    try:
                        real_key = sftp.normalize(posixpath.join(remote_path, attr.filename))
                        if not _is_within(real_key, root):
                            continue
                        target_attr = sftp.stat(real_key)
                    except OSError:
                        continue  # dangling link: nothing to show
                    mode = target_attr.st_mode or 0
                    size = target_attr.st_size or 0
                    mtime = getattr(target_attr, "st_mtime", None)
                real_path = _relative_to_root(real_key, root)
                target = real_path if real_path != child_path else None
                is_dir = stat_module.S_ISDIR(mode)
                if not is_linked_entry_visible(
                    child_path, is_dir, target, rules, case_insensitive=False
                ):
                    continue
                entries.append(
                    DirEntry(
                        name=attr.filename,
                        path=child_path,
                        is_dir=is_dir,
                        size=size,
                        mtime=float(mtime) if mtime is not None else None,
                        real_key=real_key if is_dir else None,
                        target=target,
                    )
                )
            return entries
        finally:
            _close_sftp(sftp)
    finally:
        client.close()


class _Block:
    """One block of a file _SFTPReader asked for: what arrived of it so far,
    and whether the file ended inside it."""

    __slots__ = ("offset", "length", "data", "ended")

    def __init__(self, offset: int, length: int):
        self.offset = offset
        self.length = length
        self.data: bytes | bytearray = b""
        self.ended = False

    @property
    def missing(self) -> int:
        return self.length - len(self.data)


class _SFTPReader:
    """Reads `length` bytes from `offset` of an open SFTP file, in order,
    asking ahead for at most SFTP_WINDOW_BLOCKS blocks of SFTP_BLOCK_BYTES:
    more are asked for only once the oldest were handed over, so the memory a
    read uses doesn't depend on the file's size, on how fast the answers come,
    on their order or on their size.

    Requests are sent and answers read by the caller's thread, inside read().
    An answer shorter than its request asks for the rest of that block alone;
    an empty one, or one longer than its request, is a SourceError. The read
    ends early where the file does.

    Used in a `with` block: once closed it holds nothing, and an answer that
    arrives later (while paramiko waits for another one on the same
    connection) is dropped. Each read of a handle has a reader of its own, so
    nothing passes from one to the next.

    This is the only code that relies on how paramiko's SFTPClient pairs
    requests with answers: `_async_request(self, ...)` sends a request and
    returns its number, `_read_response()` reads one answer and gives it to
    `_async_response` here, and `_convert_status` raises what a status says
    (tests/test_ssh_reader.py runs it against paramiko's own server)."""

    def __init__(self, remote: paramiko.SFTPFile, offset: int, length: int):
        self._sftp = remote.sftp
        self._handle = remote.handle
        self._next = offset
        self._end = offset + length
        # The blocks asked for and not handed over yet, in the file's order,
        # and those of them with a request still unanswered, by its number.
        self._window: deque[_Block] = deque()
        self._unanswered: dict[int, _Block] = {}
        self._closed = False

    def __enter__(self) -> "_SFTPReader":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._window.clear()
        self._unanswered.clear()

    def read(self, size: int = -1) -> bytes:
        """The next block, b"" at the end. One block whatever `size` says:
        callers ask for more than a block and take what comes."""
        if self._closed:
            return b""
        if len(self._window) <= SFTP_WINDOW_BLOCKS - SFTP_REFILL_BLOCKS:
            while self._next < self._end and len(self._window) < SFTP_WINDOW_BLOCKS:
                block = _Block(self._next, min(SFTP_BLOCK_BYTES, self._end - self._next))
                self._next += block.length
                self._window.append(block)
                self._ask(block)
        if not self._window:
            return b""
        block = self._window[0]
        while block.missing and not block.ended:
            self._sftp._read_response()
        self._window.popleft()
        if block.ended:
            self.close()
        return bytes(block.data)

    def _ask(self, block: _Block) -> None:
        """Sends the request for what `block` still misses. A connection
        found closed while sending is the same error as one found closed
        while waiting for an answer (paramiko's `_read_response`)."""
        try:
            number = self._sftp._async_request(
                self,
                CMD_READ,
                self._handle,
                int64(block.offset + len(block.data)),
                block.missing,
            )
        except TimeoutError:
            raise
        except (EOFError, OSError) as exc:
            raise paramiko.SSHException(f"Server connection dropped: {exc}") from exc
        self._unanswered[number] = block

    def _async_response(self, kind: int, msg: paramiko.Message, number: int) -> None:
        """Called by paramiko, inside `_read_response`, with the answer to
        the request `number`. Only the data is kept, never the message."""
        block = self._unanswered.pop(number, None)
        if block is None:
            return  # closed meanwhile
        if kind == CMD_STATUS:
            try:
                self._sftp._convert_status(msg)
            except EOFError:
                block.ended = True
                return
        if kind != CMD_DATA:
            raise collector_base.SourceError(f"SFTP read answered with message type {kind}")
        data = msg.get_string()
        if not data or len(data) > block.missing:
            raise collector_base.SourceError(
                f"SFTP read of {block.missing} bytes answered with {len(data)}"
            )
        if len(data) == block.length:
            block.data = data
            return
        # In one buffer, so a block that comes in many answers takes no more
        # room than one that comes whole.
        if not block.data:
            block.data = bytearray()
        block.data += data
        if block.missing:
            self._ask(block)


def fetch_file(
    source: Source, relative_path: str, destination: Path, *, target_check: TargetCheck = None
) -> None:
    """Fetch-on-open into `destination` — always a fresh transfer, the
    caller (scratch.py) never reuses a prior fetch's bytes. A file over
    MAX_FETCH_MB is refused before the transfer starts, from its size. The
    copy stops at that size: what is written to the file while it is copied
    is left to the Tail.

    The handle is checked to be the file the rules were checked on before
    the copy and again after it (_require_opened_is_checked); a copy that
    fails the second check is deleted."""
    limit = collector_base.max_fetch_bytes()
    client = _connect(source)
    try:
        sftp = _open_sftp(client)
        try:
            remote_path, attributes = _resolve_file(sftp, source, relative_path, target_check)
            size = attributes.st_size or 0
            if size > limit:
                raise collector_base.too_large(size, limit)
            fetch_control.expect(size)
            with _open_file(sftp, remote_path) as remote:
                _require_opened_is_checked(
                    sftp, source, relative_path, remote_path, attributes, remote
                )
                # Asks for the listed size ahead, a window at a time, and reads
                # no further than it.
                with _SFTPReader(remote, 0, size) as reader:
                    collector_base.copy_with_limit(reader, destination, limit, stop_at=size)
                try:
                    _require_opened_is_checked(
                        sftp, source, relative_path, remote_path, attributes, remote
                    )
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
        finally:
            _close_sftp(sftp)
    finally:
        client.close()


@contextmanager
def local_copy(source: Source, relative_path: str, *, target_check: TargetCheck = None):
    """Yields a local filesystem path with `relative_path`'s content, for
    callers (api/archive.py) that need to run zipfile/tarfile/gzip against
    it — remote protocols have no choice but to fetch a copy first."""
    with scratch_temp_dir() as tmp:
        path = Path(tmp) / "fetched"
        fetch_file(source, relative_path, path, target_check=target_check)
        yield path


def read_range(
    source: Source,
    relative_path: str,
    offset: int,
    length: int,
    head: int = 0,
    *,
    target_check: TargetCheck = None,
) -> collector_base.RangeRead:
    """Incremental follow: the file's size, its first `head` bytes and
    up to `length` bytes from `offset`, read as pipelined SFTP requests
    (_read_range_readv) -- nothing before the offset is transferred. What
    was read is returned only once the handle is checked again to be the
    file the rules were checked on (_require_opened_is_checked)."""
    client = _connect(source)
    try:
        sftp = _open_sftp(client)
        try:
            remote_path, attributes = _resolve_file(sftp, source, relative_path, target_check)
            with _open_file(sftp, remote_path) as f:
                _require_opened_is_checked(sftp, source, relative_path, remote_path, attributes, f)
                size = f.stat().st_size or 0
                read = _read_range_readv(f, size, offset, length, head)
                _require_opened_is_checked(sftp, source, relative_path, remote_path, attributes, f)
                return read
        finally:
            _close_sftp(sftp)
    finally:
        client.close()


def _read_range_readv(
    f: paramiko.SFTPFile, size: int, offset: int, length: int, head: int
) -> collector_base.RangeRead:
    """read_range_from over SFTP: the same bounds (the head at most
    RANGE_MAX_HEAD_BYTES, the range at most RANGE_MAX_BYTES and never past
    `size`), but read with SFTPFile.readv, which sends every request before
    waiting for the first answer, instead of a seek and a read that wait for
    each 32 KiB request in turn. The head and the range go out together
    unless they overlap; from offset 0 the head is the range's start."""
    head_length = min(head, size, collector_base.RANGE_MAX_HEAD_BYTES) if head > 0 else 0
    data_length = (
        min(length, size - offset, collector_base.RANGE_MAX_BYTES)
        if offset < size and length > 0
        else 0
    )
    data_chunk = [(offset, data_length)] if data_length else []
    if not head_length:
        head_bytes, data = b"", _readv_one(f, data_chunk)
    elif offset == 0 and data_length >= head_length:
        data = _readv_one(f, data_chunk)
        head_bytes = data[:head_length]
    elif offset >= head_length:
        blocks = list(f.readv([(0, head_length), *data_chunk]))
        head_bytes, data = blocks[0], (blocks[1] if data_chunk else b"")
    else:
        # The head overlaps the range: its own requests, then the range's.
        head_bytes = _readv_one(f, [(0, head_length)])
        data = _readv_one(f, data_chunk)
    return collector_base.RangeRead(size, head_bytes, data)


def _readv_one(f: paramiko.SFTPFile, chunks: list[tuple[int, int]]) -> bytes:
    """The one block `chunks` asks for, read with readv; b"" for none."""
    return b"".join(f.readv(chunks)) if chunks else b""


class _SFTPRemote:
    """A RangedRemote over one open SFTP handle: reads go out as pipelined
    requests (_SFTPReader, one per read), and each is followed by an fstat of
    the same handle, so a file that changed size since it was opened is
    refused."""

    def __init__(self, remote: paramiko.SFTPFile, size: int):
        self._remote = remote
        self.size = size

    def _check(self) -> None:
        check_size(self.size, self._remote.stat().st_size or 0)

    def read_at(self, offset: int, length: int) -> bytes:
        with _SFTPReader(self._remote, offset, length) as reader:
            data = b"".join(iter(reader.read, b""))
        self._check()
        check_length(length, len(data))
        return data

    def copy_range(self, offset: int, length: int, dst) -> int:
        written = 0
        with _SFTPReader(self._remote, offset, length) as reader:
            while data := reader.read():
                dst.write(data)
                written += len(data)
        self._check()
        check_length(length, written)
        return written


@contextmanager
def open_ranged(source: Source, relative_path: str, *, target_check: TargetCheck = None):
    """The file opened for ranged reads (collectors/ranged.py) for the
    length of the `with` block, on one connection: resolved and checked as
    fetch_file does (containment, links and their rules, a folder refused),
    then read through the real path's handle, never the joined path. The
    handle is checked to be the file the rules were checked on before the
    block and again when it ends (_require_opened_is_checked), so what the
    block made of the reads (a member extracted, a listing) is discarded
    when that fails."""
    client = _connect(source)
    try:
        sftp = _open_sftp(client)
        try:
            remote_path, attributes = _resolve_file(sftp, source, relative_path, target_check)
            with _open_file(sftp, remote_path) as remote:
                _require_opened_is_checked(
                    sftp, source, relative_path, remote_path, attributes, remote
                )
                yield _SFTPRemote(remote, remote.stat().st_size or 0)
                _require_opened_is_checked(
                    sftp, source, relative_path, remote_path, attributes, remote
                )
        finally:
            _close_sftp(sftp)
    finally:
        client.close()
