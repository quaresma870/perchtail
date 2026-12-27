"""The document of one audit entry, and the summary that ends a JSON Lines
export of the audit log (`GET /audit/export`, app/api/audit.py).

An entry's document carries what the Audit log page shows of it, plus its
place in the hash chain (`hash_format`, `prev_hash`, `row_hash`), so a copy
of it can be checked against the chain: `python -m app.audit_verify_export`
recomputes each `row_hash` from the document with the chain key
(app/audit_hash_chain.py, `row_hash_for`). The fields it hashes are the
row's own, as stored; the names next to them (`username`,
`target_name`...) are only there to read it.

The summary is signed with the same key (`mac`), and pins the entries by a
digest of their hashes (`entries_digest`), so an entry taken out of the file,
or one put in from another export, shows even where the entries aren't
consecutive."""

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime

from app.auth.models import AuditLog
from app.timeutils import utc_iso

# The keys of an entry's document, in the order a CSV export's columns
# take; a JSON Lines line also has "record_type": "entry".
ENTRY_FIELDS = (
    "id",
    "timestamp",
    "user_id",
    "username",
    "action",
    "target_type",
    "target_id",
    "target_name",
    "target_context",
    "target_name_is_current",
    "client_ip",
    "user_agent",
    "session_id",
    "metadata",
    "hash_format",
    "prev_hash",
    "row_hash",
)

ENTRY_RECORD = "entry"
SUMMARY_RECORD = "export_summary"


@dataclass(frozen=True)
class EntryNames:
    """What an entry is about, by name, as the Audit log page shows it
    (app/api/audit.py, `entry_names`): the user's current username, and
    the target's name as recorded or, for an entry older than 0.5.3, as it
    is now (`target_name_is_current`)."""

    username: str | None = None
    target_name: str | None = None
    target_context: str | None = None
    target_name_is_current: bool = False
    target_exists: bool = False


def entry_document(row: AuditLog, names: EntryNames) -> dict:
    """One entry, keyed as ENTRY_FIELDS, with its timestamp in UTC ending
    in Z."""
    return {
        "id": row.id,
        "timestamp": utc_iso(row.timestamp),
        "user_id": row.user_id,
        "username": names.username,
        "action": row.action,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "target_name": names.target_name,
        "target_context": names.target_context,
        "target_name_is_current": names.target_name_is_current,
        "client_ip": row.client_ip,
        "user_agent": row.user_agent,
        "session_id": row.session_id,
        "metadata": row.event_metadata,
        "hash_format": row.hash_format,
        "prev_hash": row.prev_hash,
        "row_hash": row.row_hash,
    }


# Where `entries_digest` starts, before the first entry.
ENTRIES_DIGEST_START = hashlib.sha256(b"perchtail-audit-export-entries-v1").hexdigest()

# Put in front of the summary before it is signed, so its MAC can never be
# the HMAC of anything else signed with the chain key (a row's hash).
SUMMARY_MAC_DOMAIN = b"perchtail-audit-export-summary-v1\n"


def next_entries_digest(digest: str, row_hash: str | None) -> str:
    """The digest of the entries so far, `digest`, followed by one more
    entry: a SHA-256 chained over each entry's `row_hash`, in the order of
    the file, so the summary pins every entry the export holds."""
    step = f"{digest}\n{row_hash or ''}".encode("utf-8", "surrogatepass")
    return hashlib.sha256(step).hexdigest()


def summary_mac(key: bytes, summary: dict) -> str:
    """HMAC-SHA256 with the audit chain key over everything the summary
    says (every key but `mac`), as canonical JSON (sorted keys, no spaces,
    ASCII), after SUMMARY_MAC_DOMAIN. The export signs its summary with it,
    and the verifier checks it the same way."""
    signed = {k: v for k, v in summary.items() if k != "mac"}
    canonical = json.dumps(signed, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    message = SUMMARY_MAC_DOMAIN + canonical.encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def known_breaks_between(
    breaks: dict[int, dict], leaves: dict[int, str], first_id: int | None, last_id: int | None
) -> dict:
    """The recorded pre-0.5.2 race breaks and fork leaves
    (app/audit_integrity.py, `_recorded_known_breaks`) whose id is between
    `first_id` and `last_id`, as the summary lists them."""
    if first_id is None or last_id is None:
        return {"breaks": [], "leaves": []}
    return {
        "breaks": [
            {"id": row_id, "row_hash": item["row_hash"], "parent_id": item["parent_id"]}
            for row_id, item in sorted(breaks.items())
            if first_id <= row_id <= last_id
        ],
        "leaves": [
            {"id": row_id, "row_hash": row_hash}
            for row_id, row_hash in sorted(leaves.items())
            if first_id <= row_id <= last_id
        ],
    }


def summary_document(
    *,
    key: bytes,
    exported_at: datetime,
    exported_by: str | None,
    filters: dict,
    rows: int,
    first_id: int | None,
    last_id: int | None,
    chain_head: tuple[int, str] | None,
    anchor: tuple[int | None, str | None] | None,
    entries_digest: str,
    known_breaks: dict,
) -> dict:
    """The last line of a JSON Lines export, signed with the audit chain
    key (`mac`, summary_mac). `chain_head` is the last signed row when the
    export started, whatever its filters; `anchor` the purge anchor
    (AuditChainState), or None when nothing was purged; `entries_digest`
    the digest of every entry written (next_entries_digest); `known_breaks`
    the recorded race breaks and leaves among them (known_breaks_between).
    A file without it was cut short."""
    summary = {
        "record_type": SUMMARY_RECORD,
        "exported_at": utc_iso(exported_at),
        "exported_by": exported_by,
        "filters": filters,
        "rows": rows,
        "first_id": first_id,
        "last_id": last_id,
        "chain_head": (
            {"id": chain_head[0], "row_hash": chain_head[1]} if chain_head is not None else None
        ),
        "anchor": {"row_id": anchor[0], "hash": anchor[1]} if anchor is not None else None,
        "entries_digest": entries_digest,
        "known_breaks": known_breaks,
    }
    summary["mac"] = summary_mac(key, summary)
    return summary
