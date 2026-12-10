"""Storage and search for the file-name index (#304): the engine-specific
part, kept in one module.

`file_name_entry` (app/models.py FileNameEntry) holds one row per file. On
SQLite the `file_name_fts` FTS5 table indexes its `path` with the trigram
tokenizer, which answers "contains this text" without reading every row;
triggers keep the two in step, so code only ever writes `file_name_entry`.
On PostgreSQL (#306) a pg_trgm GIN index on `path` does the same
(ensure_name_index_schema), searched with `path ILIKE '%text%'`, the text's
`\\`, `%` and `_` escaped. Either index only narrows the rows: every row is
then matched here (Matcher), so both engines return the same results. That
holds for letter case too: FTS5 and ILIKE fold case letter by letter (on
PostgreSQL, by the database's locale), never `ß` to `ss`, so a text of three
characters or more with `ß` finds only names spelled with `ß` on both.

Matching follows the explorer's filter (frontend/src/lib/explorer-scope.ts
compileMatcher), always case-insensitive:
- text: found anywhere in the file name;
- a glob (`*`, `?`): the whole name, `*` within a folder, `**` across;
- a regex: found anywhere in the name.
A pattern containing `/` is matched against the file's path in the source
instead of its name."""

import re
from collections.abc import Callable
from dataclasses import dataclass

import re2
from sqlalchemy import text
from sqlmodel import Session

from app.rules import compile_linear, glob_literal

FTS_TABLE = "file_name_fts"
# The DDL spells the table name out (no string building), like the migration.
_SCHEMA = (
    "CREATE VIRTUAL TABLE file_name_fts USING fts5("
    "path, content='file_name_entry', content_rowid='id', tokenize='trigram')",
    "CREATE TRIGGER file_name_entry_ai AFTER INSERT ON file_name_entry BEGIN "
    "INSERT INTO file_name_fts(rowid, path) VALUES (new.id, new.path); END",
    "CREATE TRIGGER file_name_entry_ad AFTER DELETE ON file_name_entry BEGIN "
    "INSERT INTO file_name_fts(file_name_fts, rowid, path) "
    "VALUES ('delete', old.id, old.path); END",
    "CREATE TRIGGER file_name_entry_au AFTER UPDATE OF path ON file_name_entry BEGIN "
    "INSERT INTO file_name_fts(file_name_fts, rowid, path) VALUES ('delete', old.id, old.path); "
    "INSERT INTO file_name_fts(rowid, path) VALUES (new.id, new.path); END",
    # Rows that were already there (an upgrade of a populated table).
    "INSERT INTO file_name_fts(file_name_fts) VALUES ('rebuild')",
)
# Trigrams need three characters; shorter text is matched without the index
# (reading every row: still quick, and right for any letter case).
_TRIGRAM = 3


# PostgreSQL (#306): a trigram GIN index on file_name_entry.path, from the
# pg_trgm extension (trusted: the database's owner may create it). Created by
# the pg_baseline migration too; migrations/env.py keeps it out of
# autogenerate and `alembic check`, since the models don't declare it.
PG_TRGM_INDEX = "ix_file_name_entry_path_trgm"
_PG_SCHEMA = (
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    "CREATE INDEX IF NOT EXISTS ix_file_name_entry_path_trgm "
    "ON file_name_entry USING gin (path gin_trgm_ops)",
)


def ensure_name_index_schema(target_engine) -> None:
    """Creates what narrows the search if missing: on SQLite the FTS5 table
    and its sync triggers, on PostgreSQL the pg_trgm extension and its index.
    Neither can be declared on the SQLModel tables, so startup, the
    migrations and the tests' session fixture call this after create_all()."""
    if target_engine.dialect.name == "postgresql":
        with target_engine.begin() as conn:
            for statement in _PG_SCHEMA:
                conn.execute(text(statement))
        return
    with target_engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :n"), {"n": FTS_TABLE}
        ).scalar()
        if exists:
            return
        for statement in _SCHEMA:
            conn.execute(text(statement))


class InvalidPattern(ValueError):
    pass


@dataclass(frozen=True)
class Matcher:
    by_path: bool
    regex: object | None  # a compiled RE2 pattern; None: plain text
    needle: str
    # The longest piece of text every match contains, to narrow the search
    # with the trigram index first ("" = no narrowing).
    literal: str

    def matches(self, path: str) -> bool:
        target = path if self.by_path else path.rsplit("/", 1)[-1]
        if self.regex is None:
            return self.needle in target.casefold()
        return self.regex.search(target) is not None


def _glob_to_regex(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(glob_literal(glob[i]))
            i += 1
    return "".join(out)


def compile_matcher(query: str, regex: bool) -> Matcher | None:
    """None for an empty query (everything matches); InvalidPattern for a
    regex that doesn't compile."""
    q = query.strip()
    if not q:
        return None
    by_path = "/" in q
    if regex:
        # RE2 runs in linear time, so no pattern can make the search hang.
        try:
            return Matcher(by_path, compile_linear(q, ignore_case=True), "", "")
        except re2.error as exc:
            raise InvalidPattern(str(exc)) from exc
    if re.search(r"[*?]", q):
        pieces = [p for p in re.split(r"[*?]+", q) if p]
        literal = max(pieces, key=len) if pieces else ""
        # RE2 like a regex (#347): many `*` can't make the search backtrack.
        return Matcher(
            by_path, compile_linear(f"^{_glob_to_regex(q)}$", ignore_case=True), "", literal
        )
    return Matcher(by_path, None, q.casefold(), q)


def _fts_phrase(literal: str) -> str:
    return '"' + literal.replace('"', '""') + '"'


def _like_contains(literal: str) -> str:
    """An ILIKE pattern for "contains this text": `\\`, `%` and `_` escaped
    (with ESCAPE '\\'), so the literal is only ever plain text."""
    escaped = literal.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_query(
    dialect: str, matcher: Matcher | None, source_ids: set[int] | None, batch: int
) -> tuple[object, dict]:
    """One batch's SELECT and its parameters (without `after`). A literal of
    three characters or more narrows the rows first with the trigram index:
    FTS5 on SQLite, `ILIKE` on the pg_trgm GIN index on PostgreSQL. Either is
    only a pre-filter, case-insensitive and never narrower than the matcher;
    search_entries decides on every row."""
    params: dict = {}
    clauses = ["e.id > :after"]
    if source_ids is not None:
        ids = sorted(source_ids)
        names = [f"s{i}" for i in range(len(ids))]
        clauses.append(f"e.source_id IN ({', '.join(':' + n for n in names)})")
        params.update(dict(zip(names, ids, strict=True)))
    join = ""
    if matcher is not None and len(matcher.literal) >= _TRIGRAM:
        if dialect == "postgresql":
            clauses.append("e.path ILIKE :pattern ESCAPE '\\'")
            params["pattern"] = _like_contains(matcher.literal)
        else:
            join = f"JOIN {FTS_TABLE} f ON f.rowid = e.id AND f.path MATCH :phrase"
            params["phrase"] = _fts_phrase(matcher.literal)
    # Built from the fixed clauses above and an int; every value from the
    # caller is a bound :parameter.
    where = " AND ".join(clauses)
    query = text(
        "SELECT e.id, e.source_id, e.path, e.size, e.mtime "  # nosec B608
        f"FROM file_name_entry e {join} WHERE {where} ORDER BY e.id LIMIT {int(batch)}"
    )
    return query, params


def search_entries(
    session: Session,
    matcher: Matcher | None,
    source_ids: set[int] | None,
    after_id: int,
    limit: int,
    visible: Callable[[int, str], bool] | None = None,
    prepare: Callable[[set[int]], None] | None = None,
) -> tuple[list[tuple[int, int, str, int, float | None]], int | None]:
    """Matching entries (id, source_id, path, size, mtime) with an id above
    `after_id`, at most `limit`, in id order, and the id to continue after
    (None when no other match follows). `source_ids` None means every source.
    Rows are read in batches and filtered here, so there's no cap on how
    many match -- only on how many come back per call. `visible(source_id,
    path)` drops rows the source's rules hide now; it's checked here, inside
    the paging, so the returned cursor never points past a hidden row (which
    would tell the caller one matched). `prepare(source_ids)` is called once
    per batch, before `visible`, with the sources of the batch's matching
    rows, so the caller can load what `visible` needs for all of them in one
    query rather than one per source."""
    if source_ids is not None and not source_ids:
        return [], None
    batch = max(limit * 4, 500)
    query, params = search_query(session.get_bind().dialect.name, matcher, source_ids, batch)
    params["after"] = after_id
    found: list[tuple[int, int, str, int, float | None]] = []
    while True:
        rows = session.execute(query, params).all()
        candidates = [row for row in rows if matcher is None or matcher.matches(row[2])]
        if prepare is not None and candidates:
            prepare({row[1] for row in candidates})
        for row in candidates:
            if visible is None or visible(row[1], row[2]):
                found.append(tuple(row))
                # One past the page: a cursor only when another match follows.
                if len(found) > limit:
                    return found[:limit], found[limit - 1][0]
        if len(rows) < batch:
            return found, None
        params["after"] = rows[-1][0]
