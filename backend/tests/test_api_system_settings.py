import uuid

import pytest
from app.api.auth import get_current_active_user
from app.api.system_settings import router as system_settings_router
from app.auth.models import GlobalCapability, Role, User
from app.db import get_session
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import select


def _make_user(session, *, is_super_admin=False, global_capabilities=None) -> User:
    role = Role(
        name=f"role-{is_super_admin}-{global_capabilities}-{uuid.uuid4().hex}",
        is_super_admin=is_super_admin,
        global_capabilities=global_capabilities or [],
    )
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username=f"user-{role.id}@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture()
def client_for(session):
    def _make(user):
        app = FastAPI()
        app.include_router(system_settings_router)
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_active_user] = lambda: user
        return TestClient(app)

    return _make


_DEFAULTS = {
    "audit_view_enabled": True,
    "audit_retention_days": 365,
    "audit_folder_listings": True,
    "source_max_roots": 20,
    "connections_view_switchable": True,
    "connections_view_default": "list",
    "update_check_enabled": True,
    "password_min_length": 12,
    "password_max_length": 128,
    "password_reject_simple": True,
    "password_reject_personal": True,
    "password_history": 0,
    "password_required_classes": 0,
    "password_max_age_days": 0,
    "explorer_sort_default": "name_asc",
    "explorer_refresh_seconds": 30,
    "tail_interval_seconds": 2,
    "source_check_minutes": 10,
    "name_index_enabled": True,
    "name_index_minutes": 30,
    "alerts_interval_seconds": 60,
    "credential_max_age_days": 90,
    "concurrency_global": 32,
    "concurrency_per_source": 8,
    "concurrency_user_transfers": 2,
    "listing_max_entries": 5000,
    "open_from_end_mb": 50,
    "backup_interval_hours": 24,
    "redaction_enabled": False,
    "redaction_downloads": True,
    "redaction_download_suffix": True,
    "require_mfa_local_accounts": True,
    "password_reset_enabled": False,
    "password_reset_minutes": 30,
    "password_context_words": [],
    "session_idle_minutes": 60,
    # Off by default on every install (#247).
    "temporary_access_enabled": False,
    "temporary_access_max_hours": 168,
    # Off on a new install; an upgraded one keeps alerts on (migration f3a7c1e5d928).
    "alerts_enabled": False,
    "password_reset_unavailable": "Set up email under Settings → Email and turn it on first",
}


def test_defaults_readable_by_any_authenticated_user(session, client_for):
    user = _make_user(session)
    client = client_for(user)

    response = client.get("/system-settings")
    assert response.status_code == 200
    assert response.json() == _DEFAULTS


def test_plain_user_cannot_update_settings(session, client_for):
    user = _make_user(session)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_view_enabled": False})
    assert response.status_code == 403


def test_admin_capability_can_toggle_audit_view(session, client_for):
    user = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_view_enabled": False})
    assert response.status_code == 200
    assert response.json() == {**_DEFAULTS, "audit_view_enabled": False}

    # Persists for a fresh read, not just echoed back from the PATCH response.
    response = client.get("/system-settings")
    assert response.json() == {**_DEFAULTS, "audit_view_enabled": False}


def test_super_admin_can_toggle_without_the_explicit_capability(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_view_enabled": False})
    assert response.status_code == 200
    assert response.json()["audit_view_enabled"] is False


def test_partial_update_leaves_other_settings_unchanged(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={})
    assert response.status_code == 200
    assert response.json() == _DEFAULTS


def test_audit_retention_days_can_be_updated(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_retention_days": 90})
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == 90

    response = client.get("/system-settings")
    assert response.json()["audit_retention_days"] == 90


@pytest.mark.parametrize("days", [1, 30, 89])
def test_audit_retention_below_the_minimum_is_refused(session, client_for, days):
    client = client_for(_make_user(session, is_super_admin=True))
    response = client.patch("/system-settings", json={"audit_retention_days": days})
    assert response.status_code == 422
    assert "90 days" in response.json()["detail"]
    assert client.get("/system-settings").json()["audit_retention_days"] == 365


@pytest.mark.parametrize(("current", "new"), [(365, 90), (0, 365), (0, 90)])
def test_only_a_super_admin_shortens_the_audit_retention(session, client_for, current, new):
    from app import system_settings
    from app.auth.models import AuditLog
    from sqlmodel import select

    system_settings.set_int(session, "audit_retention_days", current)
    session.commit()
    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])

    response = client_for(delegated).patch("/system-settings", json={"audit_retention_days": new})
    assert response.status_code == 403
    assert system_settings.get_int(session, "audit_retention_days") == current
    assert session.exec(select(AuditLog)).all() == []

    admin = _make_user(session, is_super_admin=True)
    response = client_for(admin).patch("/system-settings", json={"audit_retention_days": new})
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == new


@pytest.mark.parametrize(("current", "new"), [(365, 400), (365, 0), (90, 365)])
def test_a_delegated_admin_may_lengthen_the_audit_retention(session, client_for, current, new):
    from app import system_settings

    system_settings.set_int(session, "audit_retention_days", current)
    session.commit()
    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    response = client_for(delegated).patch("/system-settings", json={"audit_retention_days": new})
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == new


def test_only_a_super_admin_turns_off_folder_listing_auditing(session, client_for):
    from app import system_settings
    from app.auth.models import AuditLog
    from sqlmodel import select

    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    response = client_for(delegated).patch(
        "/system-settings", json={"audit_folder_listings": False}
    )
    assert response.status_code == 403
    assert system_settings.get_bool(session, "audit_folder_listings") is True
    assert session.exec(select(AuditLog)).all() == []

    admin = _make_user(session, is_super_admin=True)
    response = client_for(admin).patch("/system-settings", json={"audit_folder_listings": False})
    assert response.status_code == 200
    assert response.json()["audit_folder_listings"] is False


def test_a_delegated_admin_may_turn_folder_listing_auditing_on(session, client_for):
    from app import system_settings

    system_settings.set_bool(session, "audit_folder_listings", False)
    session.commit()
    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(delegated)

    response = client.patch("/system-settings", json={"audit_folder_listings": True})
    assert response.status_code == 200
    assert response.json()["audit_folder_listings"] is True
    # Sending the value it already has changes nothing and is not refused.
    response = client.patch("/system-settings", json={"audit_folder_listings": True})
    assert response.status_code == 200


@pytest.mark.parametrize("start", [False, True])
def test_only_a_super_admin_changes_whether_local_accounts_need_mfa(session, client_for, start):
    from app import system_settings
    from app.auth.models import AuditLog
    from sqlmodel import select

    system_settings.set_bool(session, "require_mfa_local_accounts", start)
    session.commit()
    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(delegated)
    response = client.patch("/system-settings", json={"require_mfa_local_accounts": not start})
    assert response.status_code == 403
    assert system_settings.get_bool(session, "require_mfa_local_accounts") is start
    assert session.exec(select(AuditLog)).all() == []
    # Sending the value it already has changes nothing and is not refused.
    response = client.patch("/system-settings", json={"require_mfa_local_accounts": start})
    assert response.status_code == 200

    admin = _make_user(session, is_super_admin=True)
    response = client_for(admin).patch(
        "/system-settings", json={"require_mfa_local_accounts": not start}
    )
    assert response.status_code == 200
    assert response.json()["require_mfa_local_accounts"] is (not start)
    entry = session.exec(select(AuditLog).order_by(AuditLog.id.desc())).first()
    assert entry.action == "system_settings.update"
    assert entry.event_metadata["require_mfa_local_accounts"] == {"old": start, "new": not start}


@pytest.mark.parametrize("start", [False, True])
def test_only_a_super_admin_turns_alerts_on_or_off(session, client_for, start):
    from app import system_settings
    from app.auth.models import AuditLog

    system_settings.set_bool(session, "alerts_enabled", start)
    session.commit()
    delegated = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(delegated)
    response = client.patch("/system-settings", json={"alerts_enabled": not start})
    assert response.status_code == 403
    assert response.json() == {"detail": "Only a super admin can turn alerts on or off"}
    assert system_settings.get_bool(session, "alerts_enabled") is start
    assert session.exec(select(AuditLog)).all() == []
    # Sending the value it already has changes nothing and is not refused.
    assert client.patch("/system-settings", json={"alerts_enabled": start}).status_code == 200

    admin = _make_user(session, is_super_admin=True)
    response = client_for(admin).patch("/system-settings", json={"alerts_enabled": not start})
    assert response.status_code == 200
    assert response.json()["alerts_enabled"] is (not start)
    entry = session.exec(select(AuditLog).order_by(AuditLog.id.desc())).first()
    assert entry.action == "system_settings.update"
    assert entry.event_metadata["alerts_enabled"] == {"old": start, "new": not start}


def _alert_with_progress(session):
    from app.crypto import encrypt_secret
    from app.models import Alert, AlertDelivery, AlertFileState, Protocol, Source
    from app.timeutils import utcnow

    owner = _make_user(session, global_capabilities=[GlobalCapability.manage_alerts])
    source = Source(name="s", protocol=Protocol.ssh, host="h", base_path="/var/log")
    session.add(source)
    session.commit()
    alert = Alert(
        user_id=owner.id,
        name="a",
        query="q",
        webhook_url_encrypted=encrypt_secret("https://example.com/hook"),
        created_at=utcnow(),
    )
    session.add(alert)
    session.commit()
    session.add(AlertFileState(alert_id=alert.id, source_id=source.id, file_path="a.log", offset=7))
    for _ in range(2):
        session.add(
            AlertDelivery(
                alert_id=alert.id,
                payload={"hits": [{"line": "secret line"}]},
                created_at=utcnow(),
                next_attempt_at=utcnow(),
            )
        )
    session.commit()
    return alert


def test_turning_alerts_off_drops_pending_deliveries_and_keeps_the_alerts(session, client_for):
    from app import system_settings
    from app.auth.models import AuditLog
    from app.models import Alert, AlertDelivery, AlertFileState

    system_settings.set_bool(session, "alerts_enabled", True)
    session.commit()
    alert = _alert_with_progress(session)
    admin = _make_user(session, is_super_admin=True)

    response = client_for(admin).patch("/system-settings", json={"alerts_enabled": False})
    assert response.status_code == 200
    assert session.exec(select(AlertDelivery)).all() == []
    assert [a.id for a in session.exec(select(Alert)).all()] == [alert.id]
    assert session.get(Alert, alert.id).enabled is True
    # Positions are kept while off; turning on again starts each file afresh.
    assert len(session.exec(select(AlertFileState)).all()) == 1
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "system_settings.update")
    ).all()
    assert entry.event_metadata == {
        "alerts_enabled": {"old": True, "new": False},
        "dropped_deliveries": 2,
    }


def test_turning_alerts_on_drops_every_file_position(session, client_for):
    from app.auth.models import AuditLog
    from app.models import Alert, AlertDelivery, AlertFileState

    alert = _alert_with_progress(session)
    admin = _make_user(session, is_super_admin=True)

    response = client_for(admin).patch("/system-settings", json={"alerts_enabled": True})
    assert response.status_code == 200
    assert session.exec(select(AlertFileState)).all() == []
    # Only turning off drops deliveries; the alert is untouched.
    assert len(session.exec(select(AlertDelivery)).all()) == 2
    assert session.get(Alert, alert.id) is not None
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "system_settings.update")
    ).all()
    assert entry.event_metadata == {"alerts_enabled": {"old": False, "new": True}}


def test_the_audit_entry_records_old_and_new_values(session, client_for):
    from app.auth.models import AuditLog
    from sqlmodel import select

    client = client_for(_make_user(session, is_super_admin=True))
    response = client.patch(
        "/system-settings",
        json={"audit_retention_days": 400, "audit_folder_listings": False},
    )
    assert response.status_code == 200
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "system_settings.update")
    ).all()
    assert entry.event_metadata["audit_retention_days"] == {"old": 365, "new": 400}
    assert entry.event_metadata["audit_folder_listings"] == {"old": True, "new": False}


def test_open_from_end_defaults_to_50_and_its_change_is_audited(session, client_for):
    from app import system_settings

    """Files above `open_from_end_mb` open at their end in the viewer: 50 MB
    unless changed, 0 turns it off, and a change is audited like the
    other settings, with the values before and after."""
    from app.auth.models import AuditLog
    from sqlmodel import select

    admin = _make_user(session, global_capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(admin)
    assert client.get("/system-settings").json()["open_from_end_mb"] == 50
    assert system_settings.get_int(session, "open_from_end_mb") == 50

    response = client.patch("/system-settings", json={"open_from_end_mb": 0})
    assert response.status_code == 200
    assert response.json()["open_from_end_mb"] == 0
    assert system_settings.get_int(session, "open_from_end_mb") == 0
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "system_settings.update")
    ).all()
    assert entry.event_metadata["open_from_end_mb"] == {"old": 50, "new": 0}


def test_a_secret_setting_is_recorded_only_as_changed(session, client_for, monkeypatch):
    from app.auth.models import AuditLog
    from sqlmodel import select

    monkeypatch.setattr(
        "app.api.system_settings.SECRET_SETTINGS", frozenset({"audit_retention_days"})
    )
    client = client_for(_make_user(session, is_super_admin=True))
    assert client.patch("/system-settings", json={"audit_retention_days": 400}).status_code == 200
    [entry] = session.exec(
        select(AuditLog).where(AuditLog.action == "system_settings.update")
    ).all()
    assert entry.event_metadata["audit_retention_days"] == "changed"


def test_audit_retention_days_zero_means_keep_forever_and_is_accepted(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_retention_days": 0})
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == 0


def test_audit_retention_days_rejects_negative(session, client_for):
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_retention_days": -1})
    assert response.status_code == 422


def test_explicit_null_is_ignored_not_stored_as_the_string_none(session, client_for):
    # exclude_unset still lets an explicit `null` through the Pydantic model
    # (it was "set", just to nothing) -- previously this reached
    # set_int()/set_bool() as a literal None, which stringified into a
    # SystemSetting.value no later get_int()/get_bool() call could parse
    # back (int("None") raises). It should just be a no-op instead.
    user = _make_user(session, is_super_admin=True)
    client = client_for(user)

    response = client.patch("/system-settings", json={"audit_retention_days": None})
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == 365

    # And a later read doesn't crash either -- the real symptom before this
    # fix was every subsequent GET (and the daily purge sweep) raising.
    response = client.get("/system-settings")
    assert response.status_code == 200
    assert response.json()["audit_retention_days"] == 365


def test_connections_view_settings_default_and_update(session, client_for):
    admin_client = client_for(_make_user(session, is_super_admin=True))
    got = admin_client.get("/system-settings").json()
    assert got["connections_view_default"] == "list"
    assert got["connections_view_switchable"] is True

    updated = admin_client.patch(
        "/system-settings",
        json={"connections_view_default": "tree", "connections_view_switchable": False},
    ).json()

    assert updated["connections_view_default"] == "tree"
    assert updated["connections_view_switchable"] is False


def test_connections_view_default_rejects_unknown_values(session, client_for):
    admin_client = client_for(_make_user(session, is_super_admin=True))
    response = admin_client.patch("/system-settings", json={"connections_view_default": "grid"})
    assert response.status_code == 422


@pytest.mark.parametrize("value, status", [(1, 200), (100, 200), (0, 422), (101, 422)])
def test_source_max_roots_is_bounded_by_the_hard_cap(session, client_for, value, status):
    client = client_for(_make_user(session, is_super_admin=True))
    response = client.patch("/system-settings", json={"source_max_roots": value})
    assert response.status_code == status
    if status == 200:
        assert client.get("/system-settings").json()["source_max_roots"] == value


@pytest.mark.parametrize("seconds", [1, 2, 5, 10])
def test_tail_interval_is_one_of_the_offered_values(session, client_for, seconds):
    # #283: a System setting, not each user's.
    client = client_for(_make_user(session, is_super_admin=True))

    response = client.patch("/system-settings", json={"tail_interval_seconds": seconds})
    assert response.status_code == 200
    assert client.get("/system-settings").json()["tail_interval_seconds"] == seconds


@pytest.mark.parametrize("seconds", [0, 3, 30, -1])
def test_tail_interval_refuses_other_values(session, client_for, seconds):
    client = client_for(_make_user(session, is_super_admin=True))

    response = client.patch("/system-settings", json={"tail_interval_seconds": seconds})
    assert response.status_code == 422
    assert client.get("/system-settings").json()["tail_interval_seconds"] == 2


@pytest.mark.parametrize("minutes, status", [(14, 422), (15, 200), (1440, 200), (1441, 422)])
def test_name_index_interval_is_kept_between_15_minutes_and_a_day(
    session, client_for, minutes, status
):
    admin = _make_user(session, is_super_admin=True)
    response = client_for(admin).patch("/system-settings", json={"name_index_minutes": minutes})
    assert response.status_code == status


@pytest.mark.parametrize(
    "payload, status",
    [
        ({"concurrency_global": 32, "concurrency_per_source": 8}, 200),
        ({"concurrency_user_transfers": 5}, 200),
        ({"concurrency_global": 0}, 422),
        # The ceilings: one process saturates before more could help.
        ({"concurrency_global": 32, "concurrency_per_source": 16}, 200),
        ({"concurrency_global": 33}, 422),
        ({"concurrency_per_source": 17}, 422),
        ({"concurrency_user_transfers": 8}, 200),
        ({"concurrency_user_transfers": 9}, 422),
        ({"concurrency_user_transfers": 0}, 422),
        (
            {"concurrency_global": 1, "concurrency_per_source": 1, "concurrency_user_transfers": 1},
            200,
        ),
        # More per source than in all makes no sense (#344).
        ({"concurrency_global": 12, "concurrency_per_source": 16}, 422),
        ({"concurrency_global": 2}, 422),
        ({"listing_max_entries": 100}, 200),
        ({"listing_max_entries": 99}, 422),
        ({"listing_max_entries": 20001}, 422),
        # Opening large files at their end: 0 turns it off.
        ({"open_from_end_mb": 0}, 200),
        ({"open_from_end_mb": 1}, 200),
        ({"open_from_end_mb": 100000}, 200),
        ({"open_from_end_mb": -1}, 422),
        ({"open_from_end_mb": 100001}, 422),
        ({"open_from_end_mb": 1.5}, 422),
        ({"backup_interval_hours": 24}, 200),
        ({"backup_interval_hours": 168}, 200),
        ({"backup_interval_hours": -1}, 422),
        ({"backup_interval_hours": 169}, 422),
        # The longest temporary access (#247): 1 hour to 90 days.
        ({"temporary_access_max_hours": 1}, 200),
        ({"temporary_access_max_hours": 2160}, 200),
        ({"temporary_access_max_hours": 0}, 422),
        ({"temporary_access_max_hours": 2161}, 422),
    ],
)
def test_limits_are_kept_within_their_ranges(session, client_for, payload, status):
    client = client_for(_make_user(session, is_super_admin=True))
    response = client.patch("/system-settings", json=payload)
    assert response.status_code == status
    current = client.get("/system-settings").json()
    for key, value in payload.items():
        assert (current[key] == value) is (status == 200)


def _winrm_warnings(client) -> list[dict]:
    response = client.get("/system-settings/warnings")
    assert response.status_code == 200
    return [w for w in response.json() if w["code"] == "winrm_deprecated"]


def test_winrm_sources_are_warned_about_by_count_only(session, client_for):
    from app.models import Customer, Protocol, Source

    client = client_for(_make_user(session, is_super_admin=True))
    customer = Customer(name=f"customer-{uuid.uuid4().hex}")
    session.add(customer)
    session.commit()
    ssh = Source(
        name="ssh-box", customer_id=customer.id, protocol=Protocol.ssh, host="h", base_path="/"
    )
    session.add(ssh)
    session.commit()
    assert _winrm_warnings(client) == []

    first = Source(
        name="win-secret-name",
        customer_id=customer.id,
        protocol=Protocol.winrm,
        host="win-secret-host",
        base_path="C:\Logs",
    )
    session.add(first)
    session.commit()
    [warning] = _winrm_warnings(client)
    assert warning["message"] == "1 source uses WinRM, which is deprecated."
    assert warning["help"] == "source-setup/moving-a-winrm-source"
    assert "docs/" not in warning["advice"] and ".md" not in warning["advice"]
    assert "win-secret" not in str(warning)

    session.add(
        Source(
            name="win-2",
            customer_id=customer.id,
            protocol=Protocol.winrm,
            host="w2",
            base_path="C:\Logs",
            enabled=False,
        )
    )
    session.commit()
    [warning] = _winrm_warnings(client)
    assert warning["message"] == "2 sources use WinRM, which is deprecated."

    for source in session.exec(select(Source).where(Source.protocol == Protocol.winrm)).all():
        session.delete(source)
    session.commit()
    assert _winrm_warnings(client) == []


def test_the_winrm_warning_needs_the_system_settings_capability(session, client_for):
    client = client_for(_make_user(session))
    assert client.get("/system-settings/warnings").status_code == 403


# --- values stored outside the bounds are read within them -------------------


@pytest.fixture()
def fresh_clamp_warnings(monkeypatch):
    from app import system_settings

    monkeypatch.setattr(system_settings, "_clamp_warned", set())


def _store(session, **values):
    from app.models import SystemSetting

    for key, value in values.items():
        session.add(SystemSetting(key=key, value=str(value)))
    session.commit()


_STORED_ABOVE = {
    "concurrency_global": (256, 32),
    "concurrency_per_source": (64, 16),
    "concurrency_user_transfers": (32, 8),
    "name_index_minutes": (5, 15),
}


def test_new_defaults_on_a_database_with_nothing_stored(session):
    from app import system_settings
    from app.limits import current_limits

    assert system_settings.get_int(session, "name_index_minutes") == 30
    limits = current_limits(session)
    assert (limits.global_max, limits.per_source, limits.per_user) == (32, 8, 2)


def test_stored_values_outside_the_bounds_are_clamped_everywhere(
    session, client_for, fresh_clamp_warnings
):
    from app import system_settings
    from app.limits import current_limits
    from app.name_index import interval as index_interval
    from structlog.testing import capture_logs

    _store(session, **{key: stored for key, (stored, _used) in _STORED_ABOVE.items()})
    with capture_logs() as logs:
        for key, (_stored, used) in _STORED_ABOVE.items():
            assert system_settings.get_int(session, key) == used
            assert system_settings.get_int(session, key) == used
        limits = current_limits(session)
        current = client_for(_make_user(session, is_super_admin=True)).get("/system-settings")
    assert (limits.global_max, limits.per_source, limits.per_user) == (32, 16, 8)
    assert index_interval(session).total_seconds() == 15 * 60
    body = current.json()
    for key, (_stored, used) in _STORED_ABOVE.items():
        assert body[key] == used
    warnings = [entry for entry in logs if entry["event"] == "system_settings.value_clamped"]
    assert sorted(
        (entry["key"], entry["stored"], entry["used"], entry["log_level"]) for entry in warnings
    ) == sorted((key, stored, used, "warning") for key, (stored, used) in _STORED_ABOVE.items())


def test_a_clamped_value_shown_by_the_form_can_be_saved_again(
    session, client_for, fresh_clamp_warnings
):
    _store(session, concurrency_global=64, concurrency_per_source=64)
    client = client_for(_make_user(session, is_super_admin=True))
    shown = client.get("/system-settings").json()
    response = client.patch(
        "/system-settings",
        json={key: shown[key] for key in ("concurrency_global", "concurrency_per_source")},
    )
    assert response.status_code == 200
    assert response.json()["concurrency_global"] == 32
    assert response.json()["concurrency_per_source"] == 16


def test_values_within_the_bounds_are_read_as_stored(session, fresh_clamp_warnings):
    from app import system_settings
    from structlog.testing import capture_logs

    _store(session, concurrency_global=20, name_index_minutes=60)
    with capture_logs() as logs:
        assert system_settings.get_int(session, "concurrency_global") == 20
        assert system_settings.get_int(session, "name_index_minutes") == 60
    assert not [entry for entry in logs if entry["event"] == "system_settings.value_clamped"]
