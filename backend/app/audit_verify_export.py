"""Verifies a JSON Lines export of the audit log on the PerchTail host:

    python -m app.audit_verify_export <file.jsonl> [--json]

- each entry's `row_hash` is computed again from the entry and its
  `prev_hash` with the audit chain key (app/audit_hash_chain.py,
  `row_hash_for`; the key comes from CREDENTIAL_ENCRYPTION_KEY and the
  credential salt, app/crypto.py), so an entry changed after it was
  exported, or never signed by this installation, doesn't verify;
- when the export was filtered by time only (or not at all), each entry's
  `prev_hash` must be the previous entry's `row_hash`, so no entry is
  missing between the first and the last, except at a pre-0.5.2 race break
  a super admin recorded (app/audit_integrity.py), which the summary lists
  in `known_breaks` with the fork's leaves; each of those must be in the
  file with its recorded hash;
- the file must end in its summary, signed with the same key (`mac`, see
  app/audit_documents.py), whose `rows`, `first_id`, `last_id` and
  `entries_digest` match the entries, and whose filters every entry
  matches.

Exits 0 when everything matches, 1 on the first failure (its reason and the
entry's id: hash_mismatch, chain_gap, summary_missing, summary_mismatch), 2
when the file (or the key) can't be read. Only reads: it never opens the
database nor takes the instance lock. The result is logged as
audit_export.verified or audit_export.verify_failed."""

import argparse
import hmac
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from app.audit_documents import (
    ENTRIES_DIGEST_START,
    ENTRY_FIELDS,
    ENTRY_RECORD,
    SUMMARY_RECORD,
    known_breaks_between,
    next_entries_digest,
    summary_mac,
)
from app.audit_hash_chain import row_hash_for
from app.logging_config import configure_logging, get_logger

logger = get_logger(__name__)

# Filters that keep every entry of a stretch of the chain: an export with
# only these (or none) holds consecutive entries.
_PERIOD_FILTERS = frozenset({"since", "until"})
# Every filter an export takes (GET /audit/export).
_KNOWN_FILTERS = frozenset({"action", "target_type", "target", "user_id", "since", "until"})


class UnreadableExportError(Exception):
    """The file isn't an export this can verify (exit 2)."""


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    rows: int
    first_id: int | None
    last_id: int | None
    reason: str | None = None
    failed_id: int | None = None

    def as_dict(self) -> dict:
        return {
            "result": "ok" if self.ok else "failed",
            "rows": self.rows,
            "first_id": self.first_id,
            "last_id": self.last_id,
            "reason": self.reason,
            "id": self.failed_id,
        }


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _optional(value, kind) -> bool:
    return value is None or isinstance(value, kind)


def _entry_row(entry: dict, line_number: int) -> SimpleNamespace:
    """The columns row_hash_for hashes, from an entry's document."""
    missing = [field for field in ENTRY_FIELDS if field not in entry]
    if missing:
        raise UnreadableExportError(f"line {line_number}: missing {', '.join(missing)}")
    checks = (
        _is_int(entry["id"]),
        isinstance(entry["timestamp"], str),
        entry["user_id"] is None or _is_int(entry["user_id"]),
        isinstance(entry["action"], str),
        _optional(entry["target_type"], str),
        entry["target_id"] is None or _is_int(entry["target_id"]),
        _optional(entry["metadata"], dict),
        entry["hash_format"] is None or _is_int(entry["hash_format"]),
        _optional(entry["client_ip"], str),
        _optional(entry["user_agent"], str),
        _optional(entry["session_id"], str),
        _optional(entry["prev_hash"], str),
        _optional(entry["row_hash"], str),
    )
    if not all(checks):
        raise UnreadableExportError(f"line {line_number}: a field has the wrong type")
    try:
        timestamp = datetime.fromisoformat(entry["timestamp"])
    except ValueError:
        raise UnreadableExportError(f"line {line_number}: timestamp unreadable") from None
    return SimpleNamespace(
        user_id=entry["user_id"],
        action=entry["action"],
        target_type=entry["target_type"],
        target_id=entry["target_id"],
        # Stored and hashed as naive UTC.
        timestamp=timestamp.replace(tzinfo=None),
        event_metadata=entry["metadata"],
        hash_format=entry["hash_format"],
        client_ip=entry["client_ip"],
        user_agent=entry["user_agent"],
        session_id=entry["session_id"],
    )


def _same(a: str | None, b: str | None) -> bool:
    """Two hashes alike, compared in constant time; None only matches None."""
    if a is None or b is None:
        return a is b
    encode = "utf-8", "surrogatepass"
    return hmac.compare_digest(a.encode(*encode), b.encode(*encode))


def _utc_naive(text) -> datetime | None:
    """A filter's time as naive UTC, as entries' timestamps are compared;
    None when it isn't one."""
    if not isinstance(text, str):
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value


def _string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


class _Filters:
    """The filters a summary declares, checked on each entry as the export
    applies them (app/api/audit.py, `_filter_conditions` and
    `_period_id_range`). `valid` is false when one can't be read, which
    fails the summary."""

    def __init__(self, filters):
        self.valid = isinstance(filters, dict) and set(filters) <= _KNOWN_FILTERS
        filters = filters if self.valid else {}
        self.period_only = self.valid and set(filters) <= _PERIOD_FILTERS
        self.actions = filters.get("action")
        self.target_types = filters.get("target_type")
        self.targets: list[tuple[str, int]] | None = None
        self.user_id = filters.get("user_id")
        self.since = _utc_naive(filters["since"]) if "since" in filters else None
        self.until = _utc_naive(filters["until"]) if "until" in filters else None
        if (
            ("action" in filters and not _string_list(self.actions))
            or ("target_type" in filters and not _string_list(self.target_types))
            or ("user_id" in filters and not _is_int(self.user_id))
            or ("since" in filters and self.since is None)
            or ("until" in filters and self.until is None)
        ):
            self.valid = False
        if "target" in filters:
            raw = filters["target"]
            if not _string_list(raw):
                self.valid = False
            else:
                self.targets = []
                for item in raw:
                    kind, _, raw_id = item.partition(":")
                    # ASCII digits only: str.isdigit() also takes "²",
                    # which int() refuses.
                    if not (raw_id.isascii() and raw_id.isdigit()):
                        self.valid = False
                        break
                    self.targets.append((kind, int(raw_id)))

    def _in_period(self, row: SimpleNamespace) -> bool:
        return (self.since is None or row.timestamp >= self.since) and (
            self.until is None or row.timestamp <= self.until
        )

    def matches(self, row: SimpleNamespace, *, period_end: bool) -> bool:
        """Whether an entry is one the export may hold. In an export by a
        period only, every entry from the first to the last of the period is
        exported, so only those two must fall in it (`period_end`)."""
        if self.actions is not None and not any(
            row.action.startswith(a[:-1]) if a.endswith(".*") else row.action == a
            for a in self.actions
        ):
            return False
        if self.target_types is not None or self.targets is not None:
            by_type = row.target_type in (self.target_types or [])
            by_target = any(
                row.target_type == kind and row.target_id == target_id
                for kind, target_id in self.targets or []
            )
            if not (by_type or by_target):
                return False
        if self.user_id is not None and row.user_id != self.user_id:
            return False
        if self.period_only and not period_end:
            return True
        return self._in_period(row)


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _recorded(summary: dict | None) -> tuple[dict[int, dict], dict[int, str]]:
    """The recorded race breaks (id -> {row_hash, parent_id}) and fork
    leaves (id -> row_hash) a summary lists; empty when it lists none or
    can't be read (its MAC then fails it anyway)."""
    breaks: dict[int, dict] = {}
    leaves: dict[int, str] = {}
    listed = summary.get("known_breaks") if isinstance(summary, dict) else None
    if not isinstance(listed, dict):
        return breaks, leaves
    for item in _list(listed.get("breaks")):
        if (
            isinstance(item, dict)
            and _is_int(item.get("id"))
            and isinstance(item.get("row_hash"), str)
            and "parent_id" in item
            and (item["parent_id"] is None or _is_int(item["parent_id"]))
        ):
            breaks[item["id"]] = {"row_hash": item["row_hash"], "parent_id": item["parent_id"]}
    for item in _list(listed.get("leaves")):
        if (
            isinstance(item, dict)
            and _is_int(item.get("id"))
            and isinstance(item.get("row_hash"), str)
        ):
            leaves[item["id"]] = item["row_hash"]
    return breaks, leaves


def _last_summary(lines) -> dict | None:
    """The file's last summary, read ahead of the check so the check knows
    which links it accepts (the recorded race breaks) and which rows'
    hashes it must keep. Only a hint: the check reads the summary again,
    and verifies it."""
    summary = None
    for line in lines:
        if SUMMARY_RECORD not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("record_type") == SUMMARY_RECORD:
            summary = record
    return summary


def _verify(read_lines, key: bytes) -> VerifyResult:
    """Two passes over the lines `read_lines()` gives: the summary first
    (_last_summary), then every entry."""
    hint = _last_summary(read_lines())
    hinted_filters = _Filters(hint.get("filters") if hint is not None else None)
    breaks, leaves = _recorded(hint)
    # The rows whose hashes a recorded break's parent or a recorded row
    # needs; nothing else is kept, whatever the file's size.
    keep = {item["parent_id"] for item in breaks.values() if item["parent_id"] is not None}
    keep.update(breaks, leaves)
    kept: dict[int, str | None] = {}

    rows = 0
    first_id = last_id = None
    digest = ENTRIES_DIGEST_START
    previous_hash: str | None = None
    hash_failure: int | None = None
    link_failure: int | None = None
    filter_failure: int | None = None
    last_row: tuple[int, SimpleNamespace] | None = None
    summary: dict | None = None
    extra_after_summary = False
    after_summary: int | None = None
    for line_number, line in enumerate(read_lines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise UnreadableExportError(f"line {line_number}: not JSON") from None
        if not isinstance(record, dict):
            raise UnreadableExportError(f"line {line_number}: not an object")
        kind = record.get("record_type")
        if kind == SUMMARY_RECORD:
            # A second summary: files put together.
            extra_after_summary = extra_after_summary or summary is not None
            summary = record
            continue
        if kind != ENTRY_RECORD:
            raise UnreadableExportError(f"line {line_number}: unknown record_type")
        row = _entry_row(record, line_number)
        entry_id = record["id"]
        if summary is not None and not extra_after_summary:
            # An entry after the summary: files put together.
            extra_after_summary = True
            after_summary = entry_id
        if hash_failure is None and (
            record["row_hash"] is None
            or row_hash_for(key, record["prev_hash"], row) != record["row_hash"]
        ):
            hash_failure = entry_id
        if (
            link_failure is None
            and rows > 0
            and not _same(record["prev_hash"], previous_hash)
            and not _recorded_break(record, breaks, kept, first_id)
        ):
            link_failure = entry_id
        if filter_failure is None and not hinted_filters.matches(row, period_end=rows == 0):
            filter_failure = entry_id
        if entry_id in keep:
            kept[entry_id] = record["row_hash"]
        digest = next_entries_digest(digest, record["row_hash"])
        previous_hash = record["row_hash"]
        last_row = (entry_id, row)
        rows += 1
        first_id = entry_id if first_id is None else first_id
        last_id = entry_id
    if (
        filter_failure is None
        and last_row is not None
        and not hinted_filters.matches(last_row[1], period_end=True)
    ):
        filter_failure = last_row[0]

    def failed(reason: str, failed_id: int | None) -> VerifyResult:
        return VerifyResult(False, rows, first_id, last_id, reason, failed_id)

    # What decided the links (the filters, the recorded breaks) came from
    # the summary: it counts only once the summary is the one read ahead and
    # carries the export's signature.
    mac = summary.get("mac") if summary is not None else None
    signed = (
        summary is not None
        and summary == hint
        and isinstance(mac, str)
        and _same(mac, summary_mac(key, summary))
    )
    failures = []
    if hash_failure is not None:
        failures.append((hash_failure, 0, "hash_mismatch"))
    if signed and hinted_filters.period_only and first_id is not None:
        if link_failure is not None:
            failures.append((link_failure, 1, "chain_gap"))
        # Every recorded row between the first and the last entry must be
        # in the file with its recorded hash, as the live check wants it
        # (app/audit_integrity.py, `_walk`): a fork leaf, which nothing
        # chains from, would otherwise go unnoticed.
        recorded_rows = {row_id: item["row_hash"] for row_id, item in breaks.items()}
        recorded_rows.update(leaves)
        for row_id, row_hash in recorded_rows.items():
            if first_id <= row_id <= last_id and not _same(kept.get(row_id), row_hash):
                failures.append((row_id, 1, "chain_gap"))
    if failures:
        failed_id, _order, reason = min(failures)
        return failed(reason, failed_id)
    if summary is None:
        return failed("summary_missing", None)
    if extra_after_summary:
        return failed("summary_mismatch", after_summary)
    if not signed or not hinted_filters.valid:
        return failed("summary_mismatch", None)
    if (
        summary.get("rows") != rows
        or summary.get("first_id") != first_id
        or summary.get("last_id") != last_id
        or summary.get("entries_digest") != digest
        or summary.get("known_breaks") != known_breaks_between(breaks, leaves, first_id, last_id)
    ):
        return failed("summary_mismatch", None)
    if filter_failure is not None:
        return failed("summary_mismatch", filter_failure)
    return VerifyResult(True, rows, first_id, last_id)


def _recorded_break(
    record: dict, breaks: dict[int, dict], kept: dict[int, str | None], first_id: int | None
) -> bool:
    """Whether an entry that doesn't link to the one before it is a race
    break a super admin recorded (app/audit_integrity.py): its hash is the
    recorded one, and its `prev_hash` is the hash of its recorded parent in
    the file, or that parent is older than the file's first entry. Only the
    recorded rows are accepted, never a break of the same shape."""
    recorded = breaks.get(record["id"])
    if recorded is None or not _same(record["row_hash"], recorded["row_hash"]):
        return False
    parent_id = recorded["parent_id"]
    if parent_id is None:
        return False
    if first_id is not None and parent_id < first_id:
        return True
    return parent_id in kept and _same(record["prev_hash"], kept[parent_id])


def verify_lines(lines, key: bytes) -> VerifyResult:
    """Verifies an export given as an iterable of text lines."""
    lines = list(lines)
    return _verify(lambda: iter(lines), key)


def verify_file(path: Path, key: bytes) -> VerifyResult:
    """Verifies an export file, read twice (see _verify), never whole in
    memory."""

    def read_lines():
        with path.open(encoding="utf-8") as handle:
            yield from handle

    try:
        return _verify(read_lines, key)
    except (OSError, UnicodeDecodeError) as exc:
        raise UnreadableExportError(f"can't read {path}: {type(exc).__name__}") from None


def _chain_key() -> bytes:
    """The audit chain key, without ever creating a credential salt: a
    missing one means this isn't the installation the export came from."""
    from app.config import get_settings
    from app.crypto import audit_chain_key

    salt = Path(get_settings().credential_salt_path)
    if not salt.is_file():
        raise UnreadableExportError(f"the credential salt {salt} isn't there")
    return audit_chain_key()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.audit_verify_export",
        description="Verify a JSON Lines export of the audit log against this installation's "
        "audit chain key. Only reads the file.",
    )
    parser.add_argument("file", type=Path, help="the .jsonl file exported from the Audit log page")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    configure_logging()
    try:
        result = verify_file(args.file, _chain_key())
    except UnreadableExportError as exc:
        logger.error("audit_export.verify_failed", file=str(args.file), reason="unreadable")
        if args.json:
            print(json.dumps({"result": "unreadable", "error": str(exc)}))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if result.ok:
        logger.info(
            "audit_export.verified",
            file=str(args.file),
            rows=result.rows,
            first_id=result.first_id,
            last_id=result.last_id,
        )
    else:
        logger.error(
            "audit_export.verify_failed",
            file=str(args.file),
            reason=result.reason,
            id=result.failed_id,
            rows=result.rows,
        )
    if args.json:
        print(json.dumps(result.as_dict()))
    elif result.ok:
        span = f" (ids {result.first_id} to {result.last_id})" if result.rows else ""
        print(f"OK: {result.rows} entries verified{span}.")
    else:
        at = f" at entry {result.failed_id}" if result.failed_id is not None else ""
        print(f"FAILED: {result.reason}{at}.", file=sys.stderr)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
