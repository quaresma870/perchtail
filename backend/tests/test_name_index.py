"""File-name index (#304): matching, the listing pass and the search API."""

import uuid
from datetime import timedelta

import pytest
from app import name_index, system_settings
from app.api.auth import get_current_active_user
from app.api.files import router as files_router
from app.api.sources import router as sources_router
from app.auth.models import Capability, Role, RoleGrant, ScopeType, User
from app.collectors.base import DirEntry, SourcePermissionError
from app.db import get_session
from app.models import FileNameEntry, PatternKind, Protocol, Rule, RuleType, Source
from app.name_index_store import InvalidPattern, compile_matcher, search_entries, search_query
from app.timeutils import utcnow
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel import select


def _source(session, tmp_path, **overrides) -> Source:
    defaults = dict(
        name=f"src-{uuid.uuid4().hex[:6]}",
        protocol=Protocol.local,
        host="localhost",
        base_path=str(tmp_path),
    )
    defaults.update(overrides)
    source = Source(**defaults)
    session.add(source)
    session.commit()
    session.refresh(source)
    session.add(
        Rule(
            source_id=source.id,
            order=0,
            type=RuleType.include,
            pattern="**",
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()
    return source


def _write(base, rel, text="x"):
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _paths(session, source_id):
    return sorted(
        session.exec(select(FileNameEntry.path).where(FileNameEntry.source_id == source_id)).all()
    )


def _entry(session, source_id, path, size=1):
    session.add(FileNameEntry(source_id=source_id, path=path, size=size, seen_at=utcnow()))
    session.commit()


# --- matching ---------------------------------------------------------------


def test_text_matches_the_name_anywhere_case_insensitively():
    m = compile_matcher("ERR", regex=False)
    assert m.matches("logs/app-error.log")
    assert not m.matches("errors/app.log")  # in a folder name, not the file name


def test_a_pattern_with_a_slash_matches_the_path():
    m = compile_matcher("2026/app", regex=False)
    assert m.matches("logs/2026/app.log")
    assert not m.matches("logs/2025/app.log")


def test_glob_matches_the_whole_name_and_star_stays_in_a_folder():
    m = compile_matcher("app-*.log", regex=False)
    assert m.matches("x/app-1.log")
    assert not m.matches("x/app-1.log.gz")
    deep = compile_matcher("logs/**/*.gz", regex=False)
    assert deep.matches("logs/a/b/c.gz")
    assert not compile_matcher("logs/*.gz", regex=False).matches("logs/a/c.gz")


def test_regex_is_searched_in_the_name_and_an_invalid_one_is_refused():
    m = compile_matcher(r"\.\d+$", regex=True)
    assert m.matches("logs/app.log.3")
    assert not m.matches("logs/app.log")
    with pytest.raises(InvalidPattern):
        compile_matcher("app(", regex=True)


def test_empty_query_matches_everything():
    assert compile_matcher("  ", regex=False) is None


# --- storage and search -----------------------------------------------------


def test_search_uses_the_index_for_long_text_and_like_for_short(session, tmp_path):
    source = _source(session, tmp_path)
    for path in ("a/app.log", "a/app.log.1", "b/db.log", "b/x.txt"):
        _entry(session, source.id, path)
    rows, nxt = search_entries(session, compile_matcher("app.log", False), None, 0, 50)
    assert [r[2] for r in rows] == ["a/app.log", "a/app.log.1"] and nxt is None
    rows, _ = search_entries(session, compile_matcher("db", False), None, 0, 50)
    assert [r[2] for r in rows] == ["b/db.log"]
    rows, _ = search_entries(session, compile_matcher("*.txt", False), None, 0, 50)
    assert [r[2] for r in rows] == ["b/x.txt"]


def test_search_is_limited_to_the_given_sources_and_pages(session, tmp_path):
    one = _source(session, tmp_path)
    two = _source(session, tmp_path)
    for i in range(5):
        _entry(session, one.id, f"app{i}.log")
    _entry(session, two.id, "app-other.log")
    rows, nxt = search_entries(session, compile_matcher("app", False), {one.id}, 0, 3)
    assert len(rows) == 3 and all(r[1] == one.id for r in rows) and nxt == rows[-1][0]
    rest, _ = search_entries(session, compile_matcher("app", False), {one.id}, nxt, 3)
    assert len(rest) == 2
    assert search_entries(session, None, set(), 0, 3) == ([], None)


def test_the_fts_table_follows_deletes_and_updates(session, tmp_path):
    source = _source(session, tmp_path)
    _entry(session, source.id, "keep.log")
    _entry(session, source.id, "gone.log")
    gone = session.exec(select(FileNameEntry).where(FileNameEntry.path == "gone.log")).one()
    session.delete(gone)
    session.commit()
    rows, _ = search_entries(session, compile_matcher(".log", False), None, 0, 10)
    assert [r[2] for r in rows] == ["keep.log"]


# --- the listing pass -------------------------------------------------------


def test_a_pass_adds_updates_and_removes_files(session, tmp_path):
    engine = session.get_bind()
    _write(tmp_path, "app.log")
    _write(tmp_path, "sub/deep/old.log")
    source = _source(session, tmp_path)

    result = name_index.index_source_names(source.id, engine)
    assert result.complete and result.added == 2
    assert _paths(session, source.id) == ["app.log", "sub/deep/old.log"]

    (tmp_path / "sub/deep/old.log").unlink()
    _write(tmp_path, "app.log", "longer content")
    _write(tmp_path, "new.log")
    result = name_index.index_source_names(source.id, engine)
    assert (result.added, result.changed, result.removed) == (1, 1, 1)
    assert _paths(session, source.id) == ["app.log", "new.log"]
    session.expire_all()
    row = session.get(Source, source.id)
    assert row.name_index_files == 2 and row.name_index_message is None and row.name_indexed_at


def test_rules_decide_what_is_indexed(session, tmp_path):
    _write(tmp_path, "app.log")
    _write(tmp_path, "secret/key.pem")
    source = _source(session, tmp_path)
    session.add(
        Rule(
            source_id=source.id,
            order=1,
            type=RuleType.exclude,
            pattern="secret/**",
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()
    name_index.index_source_names(source.id, session.get_bind())
    assert _paths(session, source.id) == ["app.log"]


class _FakeConnector:
    def __init__(self, tree, fail=()):
        self.tree, self.fail = tree, set(fail)

    def list_directory(self, source, rules, path=""):
        if path in self.fail:
            raise SourcePermissionError("denied")
        return self.tree.get(path, [])


def _dir(path):
    return DirEntry(name=path.rsplit("/", 1)[-1], path=path, is_dir=True, size=0)


def _file(path, size=1):
    return DirEntry(name=path.rsplit("/", 1)[-1], path=path, is_dir=False, size=size)


def test_an_unreadable_folder_keeps_what_was_indexed_below_it(session, tmp_path, monkeypatch):
    from app.collectors import registry

    source = _source(session, tmp_path)
    _entry(session, source.id, "locked/old.log")
    tree = {"": [_file("app.log"), _dir("locked")]}
    monkeypatch.setitem(registry.CONNECTORS, Protocol.local, _FakeConnector(tree, fail={"locked"}))
    result = name_index.index_source_names(source.id, session.get_bind())
    assert not result.complete and "couldn't be listed" in result.message
    assert _paths(session, source.id) == ["app.log", "locked/old.log"]


def test_a_source_that_does_not_answer_keeps_its_index(session, tmp_path, monkeypatch):
    from app.collectors import registry

    source = _source(session, tmp_path)
    _entry(session, source.id, "app.log")
    monkeypatch.setitem(registry.CONNECTORS, Protocol.local, _FakeConnector({}, fail={""}))
    result = name_index.index_source_names(source.id, session.get_bind())
    assert not result.complete and result.message
    assert _paths(session, source.id) == ["app.log"]
    session.expire_all()
    assert session.get(Source, source.id).name_index_message


def test_folders_below_the_depth_guard_are_not_listed(session, tmp_path, monkeypatch):
    from app.collectors import registry

    source = _source(session, tmp_path)
    tree, path = {}, ""
    for level in range(name_index.MAX_DEPTH + 2):
        child = f"{path}/d{level}".lstrip("/")
        tree[path] = [_dir(child), _file(f"{child}.log")]
        path = child
    monkeypatch.setitem(registry.CONNECTORS, Protocol.local, _FakeConnector(tree))
    result = name_index.index_source_names(source.id, session.get_bind())
    assert not result.complete and f"below {name_index.MAX_DEPTH} levels" in result.message
    assert result.files == name_index.MAX_DEPTH


def test_sources_opted_out_or_disabled_are_skipped(session, tmp_path):
    off = _source(session, tmp_path, name_index_enabled=False)
    disabled = _source(session, tmp_path, enabled=False)
    assert name_index.index_source_names(off.id, session.get_bind()) is None
    assert name_index.index_source_names(disabled.id, session.get_bind()) is None


def test_due_sources_are_the_stale_ones_and_none_when_off(session, tmp_path):
    fresh = _source(session, tmp_path, name_indexed_at=utcnow())
    stale = _source(session, tmp_path, name_indexed_at=utcnow() - timedelta(hours=2))
    never = _source(session, tmp_path)
    due = name_index.due_source_ids(session)
    assert due.index(never.id) < due.index(stale.id) and fresh.id not in due
    system_settings.set_bool(session, "name_index_enabled", False)
    session.commit()
    assert name_index.due_source_ids(session) == []


# --- API --------------------------------------------------------------------


def _user(session, *, super_admin=False) -> User:
    role = Role(name=f"role-{uuid.uuid4().hex}", is_super_admin=super_admin)
    session.add(role)
    session.commit()
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _grant(session, user, source, caps=(Capability.view,)):
    session.add(
        RoleGrant(
            role_id=user.role_id,
            scope_type=ScopeType.source,
            scope_id=source.id,
            capabilities=list(caps),
        )
    )
    session.commit()


@pytest.fixture()
def client_for(session):
    def _make(user):
        app = FastAPI()
        app.include_router(files_router)
        app.include_router(sources_router)
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_active_user] = lambda: user
        return TestClient(app)

    return _make


def test_search_only_returns_files_of_sources_the_user_can_view(session, tmp_path, client_for):
    mine = _source(session, tmp_path)
    other = _source(session, tmp_path)
    _entry(session, mine.id, "app.log")
    _entry(session, other.id, "app.log")
    user = _user(session)
    _grant(session, user, mine)
    body = client_for(user).get("/files", params={"q": "app"}).json()
    assert [h["source_id"] for h in body["hits"]] == [mine.id]
    assert [s["source_id"] for s in body["sources"]] == [mine.id]
    admin = _user(session, super_admin=True)
    body = client_for(admin).get("/files", params={"q": "app"}).json()
    assert {h["source_id"] for h in body["hits"]} == {mine.id, other.id}


def _statements_of_a_search(session, client, params) -> int:
    seen = []

    def count(*_args):
        seen.append(1)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", count)
    try:
        assert client.get("/files", params=params).status_code == 200
    finally:
        event.remove(bind, "before_cursor_execute", count)
    return len(seen)


SEARCHES = (
    {"q": "log"},
    {"q": "secret"},
    {"q": "*.log"},
    {"q": r"service\.log$", "regex": "true"},
)


def test_a_search_takes_as_many_statements_with_many_sources_as_with_few(
    session, tmp_path, client_for
):
    # Neither the rules nor the sources of the answer are read one source at
    # a time: with a hundred sources, that was most of a search's work.
    def search_over(count):
        sources = [_source(session, tmp_path) for _ in range(count)]
        session.add(
            Rule(
                source_id=sources[0].id,
                order=1,
                type=RuleType.exclude,
                pattern="**/secret.log",
                pattern_kind=PatternKind.glob,
            )
        )
        session.commit()
        for source in sources:
            _entry(session, source.id, "app/secret.log")
            _entry(session, source.id, "app/service.log")
        user = _user(session)
        for source in sources:
            _grant(session, user, source)
        client = client_for(user)
        # The first audit row of a run also reads the chain's state once.
        client.get("/files", params={"q": "warm-up"})
        statements = [_statements_of_a_search(session, client, p) for p in SEARCHES]
        body = client.get("/files", params={"q": "secret"}).json()
        # The rules still apply, source by source.
        assert {h["source_id"] for h in body["hits"]} == {s.id for s in sources[1:]}
        assert len(body["sources"]) == count
        return statements

    few = search_over(3)
    many = search_over(30)
    assert many == few


def test_search_refuses_an_invalid_regex_and_says_when_the_index_is_off(
    session, tmp_path, client_for
):
    source = _source(session, tmp_path)
    _entry(session, source.id, "app.log")
    admin = _user(session, super_admin=True)
    client = client_for(admin)
    assert client.get("/files", params={"q": "app(", "regex": "true"}).status_code == 422
    system_settings.set_bool(session, "name_index_enabled", False)
    session.commit()
    body = client.get("/files", params={"q": "app"}).json()
    assert body["hits"] == [] and body["index_enabled"] is False


def test_index_now_needs_run_now_and_the_index_on(session, tmp_path, client_for, monkeypatch):
    started = []
    monkeypatch.setattr(
        "app.api.sources.index_in_background", lambda sid: started.append(sid) or True
    )
    source = _source(session, tmp_path)
    viewer = _user(session)
    _grant(session, viewer, source)
    assert client_for(viewer).post(f"/sources/{source.id}/name-index").status_code == 403
    runner = _user(session)
    _grant(session, runner, source, (Capability.view, Capability.run_now))
    response = client_for(runner).post(f"/sources/{source.id}/name-index")
    assert (
        response.status_code == 202
        and response.json() == {"started": True}
        and started == [source.id]
    )
    system_settings.set_bool(session, "name_index_enabled", False)
    session.commit()
    off = client_for(runner).post(f"/sources/{source.id}/name-index")
    assert off.status_code == 409
    assert off.json()["detail"] == "The file-name index is off (Settings → Source defaults)"
    system_settings.set_bool(session, "name_index_enabled", True)
    source.name_index_enabled = False
    session.add(source)
    session.commit()
    assert client_for(runner).post(f"/sources/{source.id}/name-index").status_code == 409


def test_search_hides_files_a_rule_hides_since_the_last_pass(session, tmp_path, client_for):
    source = _source(session, tmp_path)
    _entry(session, source.id, "app.log")
    _entry(session, source.id, "secret/key.pem")
    session.add(
        Rule(
            source_id=source.id,
            order=1,
            type=RuleType.exclude,
            pattern="secret/**",
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()
    admin = _user(session, super_admin=True)
    body = client_for(admin).get("/files", params={"q": "."}).json()
    assert [h["path"] for h in body["hits"]] == ["app.log"]


def test_regex_search_uses_re2_and_refuses_what_it_cannot_run():
    assert (
        compile_matcher(r"(a+)+$", regex=True).matches("x/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaab")
        is False
    )
    with pytest.raises(InvalidPattern):
        compile_matcher(r"(?<=x)log", regex=True)  # lookbehind: not in RE2


def test_short_text_matches_any_letter_case(session, tmp_path):
    source = _source(session, tmp_path)
    _entry(session, source.id, "Évora.log")
    rows, _ = search_entries(session, compile_matcher("é", False), None, 0, 10)
    assert [r[2] for r in rows] == ["Évora.log"]


def _found(session, query):
    rows, _ = search_entries(session, compile_matcher(query, False), None, 0, 50)
    return [r[2] for r in rows]


def test_like_wildcards_and_backslashes_are_plain_text(session, tmp_path):
    source = _source(session, tmp_path)
    for path in ("a%b.log", "axb.log", "a_b.log", "ab.log", "a\\b.log", "a\\\\b.log"):
        _entry(session, source.id, path)
    assert _found(session, "a%b") == ["a%b.log"]
    assert _found(session, "a_b") == ["a_b.log"]
    assert _found(session, "a\\b") == ["a\\b.log"]
    assert _found(session, "a\\\\b") == ["a\\\\b.log"]
    assert _found(session, "%_\\") == []


def test_the_postgresql_pre_filter_escapes_the_literal_and_binds_it():
    query, params = search_query("postgresql", compile_matcher("a%b_c\\d", False), None, 500)
    assert "e.path ILIKE :pattern ESCAPE '\\'" in str(query)
    assert "a%b" not in str(query)
    assert params == {"pattern": "%a\\%b\\_c\\\\d%"}
    # Below three characters, no pre-filter: every row is matched in Python.
    _, short = search_query("postgresql", compile_matcher("a%", False), None, 500)
    assert short == {}


def test_letter_case_and_accents_match_alike_with_and_without_the_index(session, tmp_path):
    source = _source(session, tmp_path)
    for path in ("Évora.log", "evora.log", "CAFÉ-01.log", "Café-02.LOG", "cafe-03.log"):
        _entry(session, source.id, path)
    assert _found(session, "évora") == ["Évora.log"]
    assert _found(session, "EVORA") == ["evora.log"]
    assert _found(session, "café") == ["CAFÉ-01.log", "Café-02.LOG"]
    assert _found(session, "Fé-") == ["CAFÉ-01.log", "Café-02.LOG"]
    assert _found(session, "É") == ["Évora.log", "CAFÉ-01.log", "Café-02.LOG"]


def test_sharp_s_is_not_folded_to_ss_by_a_long_text(session, tmp_path):
    # FTS5 and ILIKE fold case letter by letter, so a text of three or more
    # characters with ß finds only names with ß, on both engines; a shorter
    # text is matched without the index, by casefold, where ß is "ss".
    source = _source(session, tmp_path)
    for path in ("straße.log", "STRASSE.log", "Strasse.log"):
        _entry(session, source.id, path)
    assert _found(session, "straße") == ["straße.log"]
    assert _found(session, "STRASSE") == ["STRASSE.log", "Strasse.log"]
    assert _found(session, "aße") == ["straße.log"]
    assert _found(session, "ß") == ["straße.log", "STRASSE.log", "Strasse.log"]


@pytest.mark.postgres_only
def test_postgresql_narrows_a_long_text_with_the_trigram_index(session, tmp_path):
    source = _source(session, tmp_path)
    for i in range(200):
        _entry(session, source.id, f"host-{i}/app-{i}.log")
    session.execute(text("ANALYZE file_name_entry"))
    query, params = search_query("postgresql", compile_matcher("app-17", False), None, 500)
    # The table is small: keep the planner off the sequential scan and the
    # primary key, so the plan shows which index the WHERE clause can use.
    session.execute(text("SET LOCAL enable_seqscan = off"))
    session.execute(text("SET LOCAL enable_indexscan = off"))
    plan = "\n".join(
        r[0] for r in session.execute(text(f"EXPLAIN {query.text}"), {**params, "after": 0})
    )
    assert "ix_file_name_entry_path_trgm" in plan
    # Short text: no pre-filter, so the trigram index has nothing to do.
    short, short_params = search_query("postgresql", compile_matcher("17", False), None, 500)
    plan = "\n".join(
        r[0] for r in session.execute(text(f"EXPLAIN {short.text}"), {**short_params, "after": 0})
    )
    assert "ix_file_name_entry_path_trgm" not in plan
    session.rollback()


def test_a_source_is_queued_once(monkeypatch):
    calls = []
    monkeypatch.setattr(name_index, "index_source_names", lambda sid, engine: calls.append(sid))
    # Accepted but never run, so the source stays pending.
    monkeypatch.setattr(name_index._pool, "submit", lambda fn: object())
    assert name_index._enqueue(4242, None) is True
    assert name_index._enqueue(4242, None) is False
    name_index._pending.discard(4242)


# --- rules that change after a pass -------------------------------------------


def _exclude(session, source, pattern, order=1):
    session.add(
        Rule(
            source_id=source.id,
            order=order,
            type=RuleType.exclude,
            pattern=pattern,
            pattern_kind=PatternKind.glob,
        )
    )
    session.commit()


def test_the_cursor_never_points_past_a_hidden_match(session, tmp_path, client_for):
    source = _source(session, tmp_path)
    _entry(session, source.id, "app.log")
    _entry(session, source.id, "secret/key.log")
    _exclude(session, source, "secret/**")
    admin = _user(session, super_admin=True)
    body = client_for(admin).get("/files", params={"q": "log", "limit": 1}).json()
    # A cursor here would tell the caller a hidden file also matched.
    assert [h["path"] for h in body["hits"]] == ["app.log"] and body["next_after"] is None


def test_a_rule_change_drops_the_names_it_hides_at_once(session, tmp_path, client_for):
    from app.api.rules import router as rules_router

    source = _source(session, tmp_path)
    _entry(session, source.id, "app.log")
    _entry(session, source.id, "secret/key.log")
    admin = _user(session, super_admin=True)
    client = client_for(admin)
    client.app.include_router(rules_router)
    response = client.post(
        f"/sources/{source.id}/rules", json={"type": "exclude", "pattern": "secret/**"}
    )
    assert response.status_code == 201
    session.expire_all()
    assert _paths(session, source.id) == ["app.log"]


def test_an_incomplete_pass_still_drops_what_the_rules_hide(session, tmp_path, monkeypatch):
    from app.collectors import registry

    source = _source(session, tmp_path)
    _entry(session, source.id, "locked/old.log")
    _entry(session, source.id, "secret/key.log")
    _exclude(session, source, "secret/**")
    tree = {"": [_file("app.log"), _dir("locked")]}
    monkeypatch.setitem(registry.CONNECTORS, Protocol.local, _FakeConnector(tree, fail={"locked"}))
    result = name_index.index_source_names(source.id, session.get_bind())
    assert not result.complete
    session.expire_all()
    assert _paths(session, source.id) == ["app.log", "locked/old.log"]
