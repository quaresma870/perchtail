"""The help sections the web interface links to exist: each Settings page's
`help` (frontend/src/lib/settings-nav.ts), the help buttons of the source
editor (lib/winrm-deprecation.ts and lib/base-path.ts), of Settings ->
Redaction and of Settings -> Import / export, and each
setup warning's (app/api/system_settings.py, WARNING_HELP) answers for a
super admin, and its section is in the help index."""

import re
import uuid
from pathlib import Path

import pytest
from app import help as help_content
from app.api.auth import get_current_active_user
from app.api.help import help_library
from app.api.system_settings import WARNING_HELP
from app.auth.models import Role, User
from app.main import app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"
SETTINGS_NAV = FRONTEND / "lib" / "settings-nav.ts"
# The other files whose help ids are written as such literals.
OTHER_HELP_FILES = (
    FRONTEND / "lib" / "winrm-deprecation.ts",
    FRONTEND / "routes" / "RedactionSettings.svelte",
    FRONTEND / "lib" / "base-path.ts",
    FRONTEND / "routes" / "ImportExportSettings.svelte",
)
# The format settings-nav.ts documents for its ids: `help: '<doc>/<anchor>'`.
HELP_LITERAL = re.compile(r"\bhelp: '([^']+)'")


def help_ids_in(path: Path) -> list[str]:
    return HELP_LITERAL.findall(path.read_text(encoding="utf-8"))


def settings_nav_help_ids() -> list[str]:
    return help_ids_in(SETTINGS_NAV)


def other_help_ids() -> list[str]:
    return [i for path in OTHER_HELP_FILES for i in help_ids_in(path)]


@pytest.fixture()
def super_admin_client(session):
    role = Role(name=f"help-links-{uuid.uuid4().hex}", is_super_admin=True)
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username=f"help-links-{role.id}", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    library = help_content.load_library(ROOT / "docs")
    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[help_library] = lambda: library
    yield TestClient(app)
    app.dependency_overrides.pop(get_current_active_user, None)
    app.dependency_overrides.pop(help_library, None)


def test_settings_nav_has_help_ids():
    ids = settings_nav_help_ids()
    # Every Settings page has a section; the regex must keep finding them.
    assert len(ids) >= 20
    assert len(ids) == len(set(ids))


def test_the_other_files_have_their_help_ids():
    # Four in the source editor, one in Settings -> Redaction, one in
    # Settings -> Import / export.
    assert len(help_ids_in(OTHER_HELP_FILES[0])) == 3
    assert help_ids_in(OTHER_HELP_FILES[1]) == ["redaction"]
    assert help_ids_in(OTHER_HELP_FILES[2]) == [
        "source-setup/local-disk-directories-on-the-perchtail-host-itself"
    ]
    assert help_ids_in(OTHER_HELP_FILES[3]) == ["bulk-import"]


@pytest.mark.parametrize(
    "help_id", [*settings_nav_help_ids(), *other_help_ids(), *WARNING_HELP.values()]
)
def test_every_help_id_the_interface_uses_exists(super_admin_client, help_id):
    response = super_admin_client.get(f"/help/sections/{help_id}")
    assert response.status_code == 200, help_id
    section = response.json()["id"]
    index = super_admin_client.get("/help").json()
    indexed = {
        s["id"] for group in index["groups"] for doc in group["documents"] for s in doc["sections"]
    }
    assert section in indexed
