"""Search the file-name index (#304) across every source the user can view.

Only names, sizes and times from the index; nothing is listed on the
servers. Results are paged (`after`, `limit`), with no cap on how many match
in total. The answer also says, for each source the user can view, whether
its index is on and when it last ran, so the explorer can tell which
sources the results don't cover yet."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import Session, select

from app import system_settings
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth.models import Capability, User
from app.auth.rbac import visible_source_ids
from app.db import end_transaction, get_session
from app.models import Rule, Source
from app.name_index_store import InvalidPattern, compile_matcher, search_entries
from app.rules import is_visible, rules_case_insensitive

router = APIRouter(prefix="/files", tags=["files"], route_class=ReleasingRoute)

MAX_PAGE = 1000


class FileHit(BaseModel):
    source_id: int
    path: str
    size: int
    mtime: float | None


class IndexedSource(BaseModel):
    source_id: int
    name_index_enabled: bool
    name_indexed_at: datetime | None
    name_index_files: int | None
    name_index_message: str | None


class FileSearchResult(BaseModel):
    hits: list[FileHit]
    # Pass as `after` to get the next page; None when there are no more.
    next_after: int | None
    index_enabled: bool
    sources: list[IndexedSource]


@router.get("", response_model=FileSearchResult)
def search_files(
    q: str = Query(default="", max_length=500),
    regex: bool = False,
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=MAX_PAGE),
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    try:
        matcher = compile_matcher(q, regex)
    except InvalidPattern as exc:
        raise HTTPException(status_code=422, detail="Invalid regex") from exc

    visible = visible_source_ids(session, user, Capability.view)
    query = select(Source).where(Source.enabled.is_(True))
    if visible is not None:  # None: a super admin, who sees every source
        query = query.where(Source.id.in_(visible))
    sources = session.exec(query.order_by(Source.id)).all()
    source_ids = {s.id for s in sources}

    index_enabled = system_settings.get_bool(session, "name_index_enabled")
    hits: list[FileHit] = []
    next_after = None
    if index_enabled and source_ids:
        # The index is as of its last pass; the rules are checked now, so a
        # file a rule hides since then is neither shown nor counted.
        case_insensitive = {s.id: rules_case_insensitive(s) for s in sources}
        rules: dict[int, list[Rule]] = {}

        def prepare(batch_source_ids: set[int]) -> None:
            # The rules of every source in a batch in one query, rather than
            # a query per source: with many sources, one per source was most
            # of a search's work.
            missing = sorted(batch_source_ids - rules.keys())
            if not missing:
                return
            for source_id in missing:
                rules[source_id] = []
            for rule in session.exec(select(Rule).where(Rule.source_id.in_(missing))).all():
                rules[rule.source_id].append(rule)

        def visible(source_id: int, path: str) -> bool:
            if source_id not in rules:
                prepare({source_id})
            return is_visible(path, rules[source_id], case_insensitive=case_insensitive[source_id])

        rows, next_after = search_entries(
            session, matcher, source_ids, after, limit, visible, prepare
        )
        hits = [
            FileHit(source_id=sid, path=path, size=size, mtime=mtime)
            for _id, sid, path, size, mtime in rows
        ]

    # Read before the commit, which expires every Source: read after it,
    # each one would be loaded again with a query of its own.
    indexed = [
        IndexedSource(
            source_id=s.id,
            name_index_enabled=s.name_index_enabled,
            name_indexed_at=s.name_indexed_at,
            name_index_files=s.name_index_files,
            name_index_message=s.name_index_message,
        )
        for s in sources
    ]

    # What was looked for, by whom (#300): the query, not the results. Each
    # page is its own search, so a paged one is one entry per page fetched.
    record_audit_event(
        session,
        user_id=user.id,
        action="files.search",
        metadata={
            "query": q,
            "regex": regex,
            "after": after,
            "hits": len(hits),
        },
    )
    # Committed without expiring `sources`, so building the answer below
    # doesn't load each of them again on a connection held until the
    # response is sent.
    end_transaction(session)

    return FileSearchResult(
        hits=hits,
        next_after=next_after,
        index_enabled=index_enabled,
        sources=indexed,
    )
