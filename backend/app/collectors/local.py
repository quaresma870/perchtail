import errno
import os
import shutil
import stat as stat_module
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from app.collectors import base as collector_base
from app.collectors.base import (
    DirEntry,
    DirListing,
    LinkTargetHiddenError,
    PathChangedDuringReadError,
    SourceInvalidNameError,
    TargetCheck,
    refuse_directory,
    require_target,
)
from app.config import get_settings
from app.logging_config import get_logger
from app.models import Rule, Source
from app.rules import is_dir_visible, is_linked_entry_visible
from app.scratch import scratch_temp_dir

logger = get_logger(__name__)

# Follows links inside the base path, checking the rules on their target
# (collectors/errors.py passes it a target_check). SMB and WinRM refuse
# every link instead.
FOLLOWS_LINKS = True

__all__ = [
    "DirEntry",
    "FOLLOWS_LINKS",
    "LocalPathNotAllowedError",
    "base_dir",
    "base_path_allowed",
    "fetch_file",
    "list_directory",
    "local_copy",
    "open_file",
    "readable_path",
    "resolve_file",
    "resolve_path",
]


class LocalPathNotAllowedError(PermissionError):
    pass


def _allowed_roots() -> list[str]:
    raw = get_settings().local_source_roots
    return [os.path.realpath(part.strip()) for part in raw.split(",") if part.strip()]


def base_path_allowed(base_path: str) -> bool:
    """Whether a non-system local source may use `base_path` -- it must
    resolve (symlinks included) to one of Settings.local_source_roots or
    somewhere beneath one."""
    base = os.path.realpath(base_path)
    return any(base == root or base.startswith(os.path.join(root, "")) for root in _allowed_roots())


def base_dir(source: Source) -> Path:
    """The source's base directory, resolved. Non-system sources must sit
    under an operator-allowed root (see Settings.local_source_roots) --
    re-checked here on every access, not just when the source is saved, so
    a source created before that setting existed (or after it was narrowed)
    can't keep reading."""
    if not source.is_system and not base_path_allowed(source.base_path):
        raise LocalPathNotAllowedError(
            "local sources must sit under a directory listed in LOCAL_SOURCE_ROOTS"
        )
    return Path(os.path.realpath(source.base_path))


def _real_relative(base: Path, real: Path) -> str:
    """Where `real` (resolved, inside `base`) is, relative to `base`, with
    `/` separators; "" for the base itself."""
    return "" if real == base else real.relative_to(base).as_posix()


def _resolve(source: Source, relative_path: str) -> tuple[Path, str]:
    """The resolved path inside the base path (LinkTargetHiddenError when it
    is outside it or is the base itself) and where it is relative to it.

    A chain of links that loops (ELOOP from the strict resolution) is a name
    the file system can't resolve: SourceInvalidNameError, the 404 of a
    path that isn't there, audited as `invalid_name`, decided here, before
    the open, so it is never taken for a path swapped between the check and
    the open (_open_verified). A path that isn't there, or any other error,
    is resolved as far as it goes, as before."""
    base = str(base_dir(source))
    joined = os.path.join(base, relative_path)
    # realpath + a prefix check on the separator-terminated base (rather
    # than Path.is_relative_to) is the containment pattern static analysis
    # recognizes; behaviour is the same.
    try:
        target = os.path.realpath(joined, strict=True)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise SourceInvalidNameError(relative_path) from exc
        target = os.path.realpath(joined)
    if not target.startswith(os.path.join(base, "")):
        raise LinkTargetHiddenError(relative_path)
    return Path(target), _real_relative(Path(base), Path(target))


def resolve_file(source: Source, relative_path: str, target_check: TargetCheck = None) -> Path:
    """resolve_path for a read: a folder, or a link to one, is refused
    (collectors.base.refuse_directory), with the rules checked on a link's
    target as a folder. Only a check of the path: a read opens it with
    open_file, which checks that what it opened is still this path."""
    if not relative_path:
        # The base itself (a root of a source with several): a folder, once
        # the base path is known to be allowed.
        base_dir(source)
        refuse_directory(relative_path, relative_path, target_check)
    target, real = _resolve(source, relative_path)
    if target.is_dir():
        refuse_directory(relative_path, real, target_check)
    require_target(relative_path, real, target_check)
    return target


def resolve_path(source: Source, relative_path: str, target_check: TargetCheck = None) -> Path:
    """No ephemeral scratch needed for local sources — a file already on the
    same machine as the app is inherently zero-latency and always fresh
    (as the built-in log viewer reads the app's own logs). api/archive.py uses this to
    serve plain files directly, skipping the scratch store entirely.

    The result is resolved and must stay strictly inside the source's base
    path, so a symlink under it can't point a read anywhere else on this
    host, and an empty path can't name the base directory itself. When a
    link leads somewhere else inside it, `target_check` must allow where it
    leads (collectors.base.require_target): the rules see the target, not
    only the link's name. Either refusal is a LinkTargetHiddenError.

    Only a check of the path: what is read or listed is opened by
    open_file or list_directory, which check the descriptor they opened."""
    target, real = _resolve(source, relative_path)
    require_target(relative_path, real, target_check)
    return target


# Where the kernel says what each open descriptor of this process is. Without
# it (not Linux), the opened object is compared with the path by device and
# inode instead (_is_the_checked_object).
_PROC_FD = "/proc/self/fd"

_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def _open_no_follow(path: str, *, directory: bool) -> int:
    """Opens `path` read-only without following a link at its last
    component (ELOOP when it is one). The single place a local read opens a
    path, so a test can change the path at the exact moment between the
    rules' check and the open."""
    flags = _OPEN_FLAGS | (getattr(os, "O_DIRECTORY", 0) if directory else 0)
    return os.open(path, flags)


def _is_the_checked_object(fd: int, real: Path, requested: str, *, directory: bool) -> bool:
    """Whether the descriptor `fd` is the object at `real`, the real path
    the rules were checked on, and of the kind that was asked for. With
    /proc, the kernel's own name for the descriptor must be `real`, so no
    component of the path (the object, or a folder above it) was replaced
    by a link or moved between the check and the open. Without it, the
    descriptor must have the device and inode of `real` stat'ed after the
    open, and `requested` (the joined path asked for) must still resolve
    to `real`."""
    opened = os.fstat(fd)
    if stat_module.S_ISDIR(opened.st_mode) != directory:
        return False
    if os.path.isdir(_PROC_FD):
        try:
            return os.readlink(f"{_PROC_FD}/{fd}") == str(real)
        except OSError:
            return False
    try:
        now = os.stat(real)
    except OSError:
        return False
    return (opened.st_dev, opened.st_ino) == (now.st_dev, now.st_ino) and os.path.realpath(
        requested
    ) == str(real)


def _path_changed(source: Source, relative_path: str) -> PathChangedDuringReadError:
    """The refusal of a path that is no longer what the rules were checked
    on: the same 404 as a path that isn't there, audited as
    `changed_during_read`. The log names the path asked for, never what it
    led to."""
    logger.warning("local.path_changed_during_read", source_id=source.id, path=relative_path)
    return PathChangedDuringReadError(relative_path)


def _open_verified(source: Source, relative_path: str, real: Path, *, directory: bool) -> int:
    """A descriptor of `real`, the resolved path the rules allowed for
    `relative_path`, opened without following a link and checked to be
    that object (_is_the_checked_object). Anything else, a component
    swapped for a link between the check and the open included, is
    refused (PathChangedDuringReadError) and nothing is read. The caller
    reads only from the descriptor and never opens the path again, so the
    check holds for the whole read. A file that isn't there raises
    FileNotFoundError with the path asked for."""
    try:
        fd = _open_no_follow(str(real), directory=directory)
    except FileNotFoundError as exc:
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", relative_path) from exc
    except OSError as exc:
        # A link where the checked path was: ELOOP, or ENOTDIR for a folder
        # (O_DIRECTORY is checked first).
        if exc.errno == errno.ELOOP or (
            exc.errno == errno.ENOTDIR and directory and os.path.islink(real)
        ):
            raise _path_changed(source, relative_path) from exc
        raise
    try:
        requested = os.path.join(source.base_path, relative_path)
        if not _is_the_checked_object(fd, real, requested, directory=directory):
            raise _path_changed(source, relative_path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_file(source: Source, relative_path: str, target_check: TargetCheck = None) -> BinaryIO:
    """`relative_path` opened for reading, checked as resolve_file checks
    it, then opened by descriptor and checked to be the file the rules
    allowed (_open_verified). The caller closes it, and reads and serves
    from it, never from the path."""
    target = resolve_file(source, relative_path, target_check)
    return os.fdopen(_open_verified(source, relative_path, target, directory=False), "rb")


@contextmanager
def readable_path(opened: BinaryIO) -> Iterator[Path]:
    """A path that reads the open file `opened` (from open_file), for code
    that only takes a path (zipfile, tarfile, gzip): its /proc descriptor
    link, which the kernel opens as that same file without walking the
    path again; without /proc, a copy of it in scratch, made from the
    descriptor. Valid while `opened` stays open and the block runs."""
    if os.path.isdir(_PROC_FD):
        yield Path(f"{_PROC_FD}/{opened.fileno()}")
        return
    with scratch_temp_dir() as tmp:
        copy = Path(tmp) / "fetched"
        opened.seek(0)
        with open(copy, "wb") as dst:
            shutil.copyfileobj(opened, dst)
        yield copy


def list_directory(source: Source, rules: list[Rule], relative_path: str = "") -> list[DirEntry]:
    """The folder's children the rules show. A link (a child, or the folder
    itself) is listed only when it leads inside the base path to something
    the rules show too, checked on where it leads (DirEntry.target).

    The folder is opened by descriptor and checked to be the one the rules
    were checked on (_open_verified), and its names are read from that
    descriptor, so a folder swapped for a link meanwhile is refused."""
    base = base_dir(source)
    entries = DirListing()
    directory = base
    if relative_path:
        directory = resolve_path(
            source,
            relative_path,
            lambda real: is_dir_visible(real, rules, case_insensitive=False),
        )
        real_dir = _real_relative(base, directory)
        entries.real_dir = real_dir if real_dir != relative_path else None
    fd = _open_verified(source, relative_path, directory, directory=True)
    try:
        with os.scandir(fd) as listed:
            children = sorted(listed, key=lambda entry: entry.name)
        for child in children:
            child_path = f"{relative_path}/{child.name}" if relative_path else child.name
            real_child = directory / child.name
            try:
                if child.is_symlink():
                    real_child = Path(os.path.realpath(directory / child.name))
                    if not real_child.is_relative_to(base):
                        continue
                # Both through the folder's descriptor, following a link.
                is_dir = child.is_dir()
                info = child.stat()
            except OSError:
                continue  # a dangling link, or gone since the folder was read
            real_path = _real_relative(base, real_child)
            target = real_path if real_path != child_path else None
            if not is_linked_entry_visible(
                child_path, is_dir, target, rules, case_insensitive=False
            ):
                continue
            size = 0 if is_dir else info.st_size
            entries.append(
                DirEntry(
                    name=child.name,
                    path=child_path,
                    is_dir=is_dir,
                    size=size,
                    mtime=info.st_mtime,
                    # Where a link leads, so a recursive walk can tell a loop.
                    real_key=f"{info.st_dev}:{info.st_ino}" if is_dir else None,
                    target=target,
                )
            )
    finally:
        os.close(fd)
    return entries


def fetch_file(
    source: Source, relative_path: str, destination: Path, *, target_check: TargetCheck = None
) -> None:
    """A copy of the file, read from its checked descriptor (open_file)."""
    with open_file(source, relative_path, target_check) as src, open(destination, "wb") as dst:
        shutil.copyfileobj(src, dst)


@contextmanager
def local_copy(source: Source, relative_path: str, *, target_check: TargetCheck = None):
    """No fetch needed — the file is already local: it is opened and checked
    (open_file) and this yields a path that reads that open file
    (readable_path), not the file's own path. A file that isn't there is
    refused here, as a fetch refuses it on the other connectors, not where
    it is read (an archive opened for a member)."""
    with open_file(source, relative_path, target_check) as opened, readable_path(opened) as path:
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
    up to `length` bytes from `offset`, read from its checked descriptor."""
    with open_file(source, relative_path, target_check) as f:
        size = os.fstat(f.fileno()).st_size
        return collector_base.read_range_from(f, size, offset, length, head)
