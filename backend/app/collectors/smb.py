import ntpath
import os
from contextlib import contextmanager
from pathlib import Path

import smbclient
from smbclient._io import SMBFileTransaction, query_info
from smbprotocol.connection import Dialects
from smbprotocol.exceptions import SMBOSError
from smbprotocol.file_info import FileInformationClass, FileNameInformation, InfoType
from smbprotocol.header import NtStatus
from smbprotocol.open import CreateOptions

from app import fetch_control
from app.collectors import base as collector_base
from app.collectors.base import (
    DirEntry,
    LinkTargetHiddenError,
    PathOutsideBaseError,
    SourceError,
    SourceNotAFileError,
)
from app.collectors.ranged import check_length, check_size
from app.config import get_settings
from app.crypto import decrypt_credential
from app.logging_config import get_logger
from app.models import Rule, Source
from app.rules import is_entry_visible
from app.scratch import scratch_temp_dir

__all__ = ["DirEntry", "fetch_file", "list_directory", "local_copy", "open_ranged"]

# open_ranged reads a .zip in place (collectors/ranged.py).
RANGED_READS = True

logger = get_logger(__name__)

# smbprotocol reads this as each connection is made: after this long without
# a word from the server it sends an echo, and when that goes unanswered as
# long again it fails every pending request. Its default (600 s) kept
# a stalled server's request waiting for 20 minutes; requests themselves
# have no timeout in smbclient. An operator's own value wins.
os.environ.setdefault(
    "SMB_EXPERIMENTAL_TRANSPORT_RECEIVE_TIMEOUT", str(get_settings().remote_read_timeout_seconds)
)


def _connect_kwargs(source: Source) -> dict:
    """Shared connection kwargs for both register_session() and every
    scandir()/open_file() call below. Both matter, not just
    register_session(): smbclient's own scandir()/open_file() resolve
    their *own* session via get_smb_tree(path, port=445, ...) -- port
    defaults to 445 there too, independent of whatever was passed to
    register_session() -- so a source on a non-default port (like this
    project's own e2e test server) would silently look up a session for
    445 instead of reusing the one actually registered, falling back to an
    unauthenticated connection attempt on the wrong port entirely. Passing
    the same port (and credentials, as a defense-in-depth match against
    the same cache key) to every call, not just register_session(), is
    what actually keeps them hitting the same cached session.

    auth_protocol is pinned to NTLM rather than left at smbclient's default
    of "negotiate" (which tries Kerberos first): credential_ref only ever
    decrypts to a bare username/password (see app/crypto.py), with no
    realm/domain/KDC anywhere in the Source model, so this app has no way
    to actually supply Kerberos credentials in the first place. Left at
    "negotiate", a client environment with no Kerberos configuration at
    all (no /etc/krb5.conf) can fail the whole SPNEGO negotiation outright
    -- pyspnego.exceptions.BadMechanismError ("unable to negotiate common
    mechanism") -- instead of ever falling back to the NTLM this app
    actually authenticates with.

    require_signing and encrypt are the source's own choices: signing is
    required unless the source turns it off (smbprotocol's default, which
    the connector always used), and encryption is asked for only when the
    source wants it; otherwise the server decides, as before."""
    collector_base.require_credential(source)
    creds = decrypt_credential(source.credential_ref)
    return {
        "username": creds["username"],
        "password": creds["password"],
        "port": source.port or 445,
        "auth_protocol": "ntlm",
        "require_signing": source.smb_require_signing,
        "encrypt": True if source.smb_encrypt else None,
    }


def _unc_path(source: Source, relative_path: str = "") -> str:
    """source.base_path is the share name (optionally with a sub-path), e.g.
    "AppLogs" or "AppLogs\\nested" — see docs/source-setup.md for how the
    share itself is set up on the Windows side."""
    base = source.base_path.strip("\\/")
    tail_parts = [p for p in (base, relative_path.replace("/", "\\")) if p]
    tail = "\\".join(tail_parts)
    return f"\\\\{source.host}\\{tail}" if tail else f"\\\\{source.host}"


# FILE_ATTRIBUTE_REPARSE_POINT (MS-FSCC 2.6): junctions, directory and file
# symlinks, mount points. Windows resolves a junction on the server side,
# so one inside the share leads anywhere the account can read; they are
# never listed or followed.
_REPARSE_POINT = 0x400
# FILE_ATTRIBUTE_DIRECTORY (MS-FSCC 2.6).
_DIRECTORY = 0x10


@contextmanager
def _connection(source: Source):
    """Connect kwargs bound to a connection cache of this request alone.

    smbclient's default pool is process-wide and keyed by server and
    username: a source with the wrong password used to ride on another
    source's authenticated session to the same host. A private cache means
    every request authenticates with its own credential, and is closed when
    the request is done."""
    cache: dict = {}
    kwargs = {**_connect_kwargs(source), "connection_cache": cache}
    try:
        smbclient.register_session(
            source.host, connection_timeout=get_settings().remote_read_timeout_seconds, **kwargs
        )
        yield kwargs
    finally:
        smbclient.reset_connection_cache(fail_on_error=False, connection_cache=cache)


def _is_reparse_point(attributes: int) -> bool:
    return bool(attributes & _REPARSE_POINT)


def _require_no_reparse_points(source: Source, relative_path: str, kwargs: dict) -> None:
    """Refuses a path that goes through a junction or symlink anywhere below
    the base path (lstat does not follow the reparse point it is asked
    about). The base path itself is the operator's choice and not checked."""
    parts = [p for p in relative_path.split("/") if p]
    for depth in range(1, len(parts) + 1):
        prefix = "/".join(parts[:depth])
        attributes = smbclient.lstat(_unc_path(source, prefix), **kwargs).st_file_attributes
        if _is_reparse_point(attributes):
            logger.warning("smb.path_outside_base", source_id=source.id, path=prefix)
            raise PathOutsideBaseError(relative_path)


def _file_stat(remote_path: str, relative_path: str, kwargs: dict):
    """The stat of a path to read, refusing a folder before it is opened
    (SourceNotAFileError). SMB refuses every link, so there is no target
    to check the rules on."""
    info = smbclient.stat(remote_path, **kwargs)
    if getattr(info, "st_file_attributes", 0) & _DIRECTORY:
        raise SourceNotAFileError(f"{relative_path}: is a directory")
    return info


class _FileNormalizedNameInformation(FileNameInformation):
    """FILE_NORMALIZED_NAME_INFORMATION (MS-FSCC 2.4.30), asked of an open
    handle: where the file opened really is, relative to the share's root.
    Servers answer it on SMB 3.1.1 only."""

    INFO_TYPE = InfoType.SMB2_0_INFO_FILE
    INFO_CLASS = FileInformationClass.FILE_NORMALIZED_NAME_INFORMATION


# At most 64 KiB: smbprotocol sends a QUERY_INFO with a credit charge of 1,
# and a server that supports multi-credit refuses (STATUS_INVALID_PARAMETER)
# a request whose response may be longer than one credit covers (MS-SMB2
# 3.3.5.2.5). Room for a name of 32,766 UTF-16 characters after the
# structure's 4-byte length; a longer one is refused (STATUS_BUFFER_OVERFLOW).
_NORMALIZED_NAME_BUFFER = 65536


class _NameRefused(Exception):
    """The handle's normalized name can't be compared: the open is refused
    as a link to something hidden (`reason` is logged)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _normalized_name(raw) -> str:
    """The normalized name of the file `raw` (smbclient's raw file object)
    has open. Raises _NameRefused when the server answers
    STATUS_NOT_SUPPORTED, which Windows does for a file reached through a
    junction out of the share, or STATUS_BUFFER_OVERFLOW, a name longer than
    the buffer, and an actionable SourceError when it answers anything else
    (a server that doesn't implement FileNormalizedNameInformation)."""
    buffer = min(_NORMALIZED_NAME_BUFFER, raw.fd.connection.max_transact_size)
    try:
        with SMBFileTransaction(raw) as transaction:
            query_info(transaction, _FileNormalizedNameInformation, output_buffer_length=buffer)
    except SMBOSError as exc:
        if exc.ntstatus == NtStatus.STATUS_NOT_SUPPORTED:
            raise _NameRefused("outside_share") from exc
        if exc.ntstatus == NtStatus.STATUS_BUFFER_OVERFLOW:
            raise _NameRefused("name_too_long") from exc
        status = f"0x{exc.ntstatus:08X}"
        logger.error(
            "smb.normalized_name_unavailable",
            ntstatus=status,
            message="The SMB server negotiated SMB 3.1.1 but didn't answer "
            "FileNormalizedNameInformation on an open file; PerchTail reads nothing it "
            "can't confirm. Update the server (Samba) or reach the host with the push agent.",
        )
        raise SourceError(
            f"FileNormalizedNameInformation refused: {status}",
            public_message="The SMB server didn't confirm where the opened file is "
            f"(FileNormalizedNameInformation, NT status {status}), so PerchTail didn't read "
            "it. Update the SMB server, or reach this host with the push agent.",
        ) from exc
    return transaction.results[0]["file_name"].get_value()


def _share_relative(remote_path: str) -> str:
    """A UNC path (\\\\host\\share\\a\\b) without its host and share, normalized
    as smbclient normalizes the path it opens (ntpath.normpath: `/` made
    `\\`, separators repeated and `.` taken out), so the name the server
    answers is compared with what was really asked of it."""
    parts = [p for p in ntpath.normpath(remote_path).split("\\") if p]
    return "\\".join(parts[2:])


def _require_opened_is_asked(source: Source, relative_path: str, remote_path: str, opened) -> None:
    """Refuses, on the handle just opened, a file that isn't the one the
    reparse point check (_require_no_reparse_points) looked at: a junction
    or symlink put in place between that check and the open. In every
    dialect, the file is opened with FILE_OPEN_REPARSE_POINT, so a link in
    its own place is opened as the link and refused here; on SMB 3.1.1 the
    handle's normalized name must also be the path asked for, which catches
    a junction in a folder above it (Windows follows those on the server).
    Before 3.1.1 nothing tells a folder above it that became a junction
    after the check (docs/source-setup.md). Each refusal is a
    LinkTargetHiddenError: 404, audited as link_target_hidden."""
    raw = getattr(opened, "raw", opened)
    reason = None
    if _is_reparse_point(raw.fd.file_attributes):
        reason = "reparse_point"
    elif raw.fd.connection.dialect >= Dialects.SMB_3_1_1:
        try:
            name = _normalized_name(raw)
        except _NameRefused as refused:
            reason = refused.reason
        else:
            if name.strip("\\").casefold() != _share_relative(remote_path).casefold():
                reason = "other_name"
    if reason is not None:
        logger.warning(
            "smb.path_outside_base",
            source_id=source.id,
            path=relative_path,
            stage="opened",
            reason=reason,
        )
        raise LinkTargetHiddenError(relative_path)


@contextmanager
def _open_checked(source: Source, relative_path: str, remote_path: str, kwargs: dict, **options):
    """smbclient.open_file for reading, tolerating other readers, writers
    and deleters (share_access="rwd", .NET FileShare.ReadWrite | Delete, so
    the live log a service has open for writing can be read), opening a
    link as the link itself, and checked on the open handle
    (_require_opened_is_asked) before anything is read from it."""
    with smbclient.open_file(
        remote_path,
        mode="rb",
        share_access="rwd",
        create_options=CreateOptions.FILE_OPEN_REPARSE_POINT,
        **options,
        **kwargs,
    ) as opened:
        _require_opened_is_asked(source, relative_path, remote_path, opened)
        yield opened


def _mtime(smb_info) -> float | None:
    """last_write_time off the listing (a UTC datetime in smbprotocol), as
    seconds since the epoch."""
    written = getattr(smb_info, "last_write_time", None)
    try:
        return written.timestamp() if written is not None else None
    except (AttributeError, OSError, OverflowError, ValueError):
        return None


def list_directory(source: Source, rules: list[Rule], relative_path: str = "") -> list[DirEntry]:
    """Live directory listing filtered through the rule engine. Junctions
    and symlinks are left out, without following them: one that can't be
    redirected used to fail the whole listing."""
    collector_base.require_valid_windows_name(relative_path)
    with _connection(source) as kwargs:
        _require_no_reparse_points(source, relative_path, kwargs)
        directory = _unc_path(source, relative_path)
        entries = []
        for info in smbclient.scandir(directory, **kwargs):
            # Checked before is_dir(), which would try to follow the link.
            if _is_reparse_point(info.smb_info.file_attributes):
                logger.info(
                    "smb.reparse_point_skipped",
                    source_id=source.id,
                    path=f"{relative_path}/{info.name}" if relative_path else info.name,
                )
                continue
            child_path = f"{relative_path}/{info.name}" if relative_path else info.name
            is_dir = info.is_dir()
            if not is_entry_visible(child_path, is_dir, rules, case_insensitive=True):
                continue
            # info.smb_info.end_of_file (not info.stat().st_size): it comes
            # straight off the listing, and SMBDirEntry.stat() would open a
            # session of its own without this request's credentials.
            size = 0 if is_dir else info.smb_info.end_of_file
            entries.append(
                DirEntry(
                    name=info.name,
                    path=child_path,
                    is_dir=is_dir,
                    size=size,
                    mtime=_mtime(info.smb_info),
                )
            )
        return entries


def fetch_file(source: Source, relative_path: str, destination: Path) -> None:
    """Fetch-on-open into `destination` — always a fresh transfer, never
    reused."""
    collector_base.require_valid_windows_name(relative_path)
    with _connection(source) as kwargs:
        _require_no_reparse_points(source, relative_path, kwargs)
        remote_path = _unc_path(source, relative_path)
        limit = collector_base.max_fetch_bytes()
        # Refuse before transferring anything when the size is already over
        # the cap. The copy stops at this size: what is written to the
        # file while it is copied is left to the Tail.
        size = _file_stat(remote_path, relative_path, kwargs).st_size
        if size > limit:
            raise collector_base.too_large(size, limit)
        fetch_control.expect(size)
        with _open_checked(source, relative_path, remote_path, kwargs) as src:
            collector_base.copy_with_limit(src, destination, limit, stop_at=size)


@contextmanager
def local_copy(source: Source, relative_path: str):
    with scratch_temp_dir() as tmp:
        path = Path(tmp) / "fetched"
        fetch_file(source, relative_path, path)
        yield path


def read_range(
    source: Source, relative_path: str, offset: int, length: int, head: int = 0
) -> collector_base.RangeRead:
    """Incremental follow: the file's size, its first `head` bytes and
    up to `length` bytes from `offset` -- SMB reads at an offset, so nothing before it is
    transferred. Opened like fetch_file, tolerating the writer."""
    collector_base.require_valid_windows_name(relative_path)
    with _connection(source) as kwargs:
        _require_no_reparse_points(source, relative_path, kwargs)
        remote_path = _unc_path(source, relative_path)
        _file_stat(remote_path, relative_path, kwargs)
        with _open_checked(source, relative_path, remote_path, kwargs) as f:
            size = smbclient.stat(remote_path, **kwargs).st_size
            return collector_base.read_range_from(f, size, offset, length, head)


class _SMBRemote:
    """A RangedRemote over one open SMB handle (unbuffered, so a read asks
    for what it needs and no more). After each read the path is stat'ed
    again: a file that changed size, or was replaced by another under its
    name (rotated), since it was opened is refused."""

    def __init__(self, remote, size: int, current_size):
        self._remote = remote
        self._current_size = current_size
        self.size = size

    def _read(self, offset: int, length: int, write) -> int:
        self._remote.seek(offset)
        done = 0
        while done < length:
            data = self._remote.read(length - done)
            if not data:
                break
            write(data)
            done += len(data)
        check_size(self.size, self._current_size())
        check_length(length, done)
        return done

    def read_at(self, offset: int, length: int) -> bytes:
        parts: list[bytes] = []
        self._read(offset, length, parts.append)
        return b"".join(parts)

    def copy_range(self, offset: int, length: int, dst) -> int:
        return self._read(offset, length, dst.write)


@contextmanager
def open_ranged(source: Source, relative_path: str):
    """The file opened for ranged reads (collectors/ranged.py) for the
    length of the `with` block, on one connection: checked as fetch_file
    checks it (no junction or symlink below the base path, a folder
    refused) and opened like it, tolerating the writer."""
    collector_base.require_valid_windows_name(relative_path)
    with _connection(source) as kwargs:
        _require_no_reparse_points(source, relative_path, kwargs)
        remote_path = _unc_path(source, relative_path)
        size = _file_stat(remote_path, relative_path, kwargs).st_size
        with _open_checked(source, relative_path, remote_path, kwargs, buffering=0) as remote:
            yield _SMBRemote(remote, size, lambda: smbclient.stat(remote_path, **kwargs).st_size)
