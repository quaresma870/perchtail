"""app.db.all_rows and all_detached: the rows a plain select returns, with
the same values, read on SQLite in one step of the statement."""

from datetime import datetime

from app.db import all_detached, all_rows
from app.models import Customer, Folder, Protocol, Rule, RuleType, Source
from sqlalchemy import event, func
from sqlalchemy import inspect as sa_inspect
from sqlmodel import select


def _seed(session) -> list[Source]:
    customer = Customer(name="Contoso «Ops» ✓")
    session.add(customer)
    session.commit()
    folder = Folder(name="eu", customer_id=customer.id)
    session.add(folder)
    session.commit()
    sources = [
        Source(
            name="web-1",
            customer_id=customer.id,
            folder_id=folder.id,
            protocol=Protocol.ssh,
            host="web-1.example.com",
            port=22,
            base_path="/var/log",
            status="ok",
            status_checked_at=datetime(2026, 12, 1, 20, 4, 37, 123456),
            name_index_files=12,
        ),
        Source(
            name="files-1",
            customer_id=customer.id,
            protocol=Protocol.smb,
            host="files-1",
            base_path="logs",
            roots=[{"label": "App", "path": "app"}, {"label": "Web", "path": "web"}],
            smb_require_signing=False,
            smb_encrypt=True,
            enabled=False,
            tls_ca_pem="-----BEGIN CERTIFICATE-----\nAAA\n-----END CERTIFICATE-----\n",
            agent_features="redaction/1,links/1",
            status_message='quotes " and \\ backslashes',
        ),
        Source(
            name="agent-1",
            customer_id=customer.id,
            protocol=Protocol.agent,
            host="",
            base_path="/",
            name_index_enabled=False,
        ),
    ]
    session.add_all(sources)
    session.commit()
    session.add(Rule(source_id=sources[0].id, order=1, type=RuleType.include, pattern="**"))
    session.add(Rule(source_id=sources[0].id, order=2, type=RuleType.exclude, pattern="*.gz"))
    session.add(Rule(source_id=sources[1].id, order=1, type=RuleType.include, pattern="**"))
    session.commit()
    return sources


def _columns(instance) -> dict:
    return {c.key: getattr(instance, c.key) for c in type(instance).__table__.columns}


def test_all_detached_gives_the_columns_a_plain_select_gives(session):
    _seed(session)
    expected = {s.id: _columns(s) for s in session.exec(select(Source)).all()}
    session.expunge_all()

    detached = all_detached(session, Source)

    assert {s.id: _columns(s) for s in detached} == expected
    by_name = {s.name: s for s in detached}
    assert by_name["web-1"].protocol is Protocol.ssh
    assert by_name["web-1"].status_checked_at == datetime(2026, 12, 1, 20, 4, 37, 123456)
    assert by_name["files-1"].roots == [
        {"label": "App", "path": "app"},
        {"label": "Web", "path": "web"},
    ]
    assert by_name["files-1"].smb_require_signing is False
    assert by_name["files-1"].enabled is False
    assert by_name["agent-1"].roots is None
    # Outside the session: nothing is loaded through them, nothing saved.
    assert all(s not in session for s in detached)
    assert all(sa_inspect(s).transient for s in detached)


def test_all_detached_builds_what_the_constructor_builds(session):
    # Built without the model's constructor: the same values as
    # model(**columns), and the pydantic state of an instance the ORM loads
    # (relationships not loaded, nothing marked as set).
    _seed(session)
    for model in (Source, Folder):
        detached = sorted(all_detached(session, model), key=lambda m: m.id)
        built = [model(**_columns(m)) for m in detached]
        assert [m.model_dump() for m in detached] == [m.model_dump() for m in built]
        for instance in detached:
            assert instance.__pydantic_fields_set__ == set()
    source = all_detached(session, Source)[0]
    assert source.customer is None and source.folder is None and source.rules == []


def test_all_detached_instances_are_as_the_orm_loads_them(session):
    _seed(session)
    for model in (Source, Folder):
        instances = all_detached(session, model)
        twins = all_detached(session, model)
        for instance, twin in zip(instances, twins, strict=True):
            state = sa_inspect(instance)
            assert state.transient and not state.modified
            assert instance.__pydantic_fields_set__ == set()
            assert instance.__pydantic_extra__ is None
            assert instance.__pydantic_private__ is None
            assert instance == twin and instance.model_copy() == instance


def test_all_detached_filters(session):
    _seed(session)
    names = sorted(s.name for s in all_detached(session, Source, Source.enabled.is_(True)))
    assert names == ["agent-1", "web-1"]
    assert [f.name for f in all_detached(session, Folder)] == ["eu"]


def test_all_rows_gives_the_rows_a_plain_select_gives(session):
    sources = _seed(session)
    statement = select(Rule.source_id, func.count()).group_by(Rule.source_id)
    expected = sorted(tuple(row) for row in session.exec(statement).all())

    assert (
        sorted(all_rows(session, statement))
        == expected
        == [
            (sources[0].id, 2),
            (sources[1].id, 1),
        ]
    )
    assert all_rows(session, select(Customer.id).where(Customer.id == -1)) == []


def test_all_rows_reads_many_rows_in_one_step_on_sqlite(session):
    _seed(session)
    if session.get_bind().dialect.name != "sqlite":
        return
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args):
        statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        rows = all_rows(session, select(Source.id, Source.name))
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(rows) == 3
    assert len(statements) == 1
    assert "json_group_array" in statements[0]
