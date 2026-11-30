"""In-app help (app/help.py, app/api/help.py): loading, private blocks,
sections and anchors, the audience map, rendering, search and images."""

import re
import uuid
from pathlib import Path

import pytest
from app import help as help_content
from app.api.auth import get_current_active_user
from app.api.help import help_library
from app.auth.models import GlobalCapability, Role, User
from app.config import default_help_docs_dir
from app.main import app
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

REAL_DOCS = Path(__file__).resolve().parents[2] / "docs"


def _user(session, *, super_admin=False, capabilities=()) -> User:
    role = Role(
        name=f"help-{uuid.uuid4().hex}",
        is_super_admin=super_admin,
        global_capabilities=list(capabilities),
    )
    session.add(role)
    session.commit()
    session.refresh(role)
    user = User(username=f"help-{role.id}@example.com", role_id=role.id)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture()
def plain(session):
    return _user(session)


@pytest.fixture()
def user_admin(session):
    return _user(session, capabilities=[GlobalCapability.manage_users])


@pytest.fixture()
def super_admin(session):
    return _user(session, super_admin=True)


def _write_docs(root: Path, docs: dict[str, str]) -> Path:
    docs_dir = root / "docs"
    (docs_dir / "images").mkdir(parents=True)
    for name, text in docs.items():
        (docs_dir / f"{name}.md").write_text(text, encoding="utf-8")
    return docs_dir


@pytest.fixture()
def client_for():
    def _make(user, library):
        app.dependency_overrides[get_current_active_user] = lambda: user
        app.dependency_overrides[help_library] = lambda: library
        return TestClient(app)

    yield _make
    app.dependency_overrides.pop(get_current_active_user, None)
    app.dependency_overrides.pop(help_library, None)


@pytest.fixture(scope="module")
def real_library():
    return help_content.load_library(REAL_DOCS)


GUIDE = """# User guide

Intro text.

## Browsing

Browse things.

```sh
## not a heading
```

### Folders

Folder text.

## Browsing

Again.

## Tabs

Tab text.
"""


# --- Sections and anchors ---------------------------------------------------


def test_document_is_split_at_its_level_two_headings(tmp_path):
    library = help_content.load_library(_write_docs(tmp_path, {"user-guide": GUIDE}))
    document = library.documents["user-guide"]
    assert document.title == "User guide"
    assert [s.id for s in document.sections] == [
        "user-guide",
        "user-guide/browsing",
        "user-guide/browsing-1",
        "user-guide/tabs",
    ]
    top, browsing, again, _ = document.sections
    assert top.title == "User guide" and "Intro text." in top.text
    # The ## inside a code block doesn't start a section.
    assert "## not a heading" in browsing.text
    assert "Folder text." in browsing.text
    assert again.title == "Browsing" and again.text == "Again."


def test_anchors_follow_github(tmp_path):
    assert help_content.github_anchor("Settings → Agents") == "settings--agents"
    assert (
        help_content.github_anchor("Deployment: reverse proxy (nginx + TLS)")
        == "deployment-reverse-proxy-nginx--tls"
    )
    assert help_content.github_anchor("`HELP_DOCS_DIR` and_more") == "help_docs_dir-and_more"
    assert (
        help_content.github_anchor('"Too many failed login attempts. Try again later."')
        == "too-many-failed-login-attempts-try-again-later"
    )
    text = "# Doc\n\n## Same\n\na\n\n## Same\n\nb\n\n## Same\n\nc\n"
    library = help_content.load_library(_write_docs(tmp_path, {"doc": text}))
    assert [s.anchor for s in library.documents["doc"].sections] == [
        "",
        "same",
        "same-1",
        "same-2",
    ]


def test_deeper_heading_resolves_to_its_section(tmp_path, client_for, plain):
    library = help_content.load_library(_write_docs(tmp_path, {"user-guide": GUIDE}))
    client = client_for(plain, library)
    body = client.get("/help/sections/user-guide/folders").json()
    assert body["id"] == "user-guide/browsing"
    assert body["anchor"] == "folders"
    assert '<h3 id="folders">Folders</h3>' in body["html"]
    assert '<h2 id="browsing">Browsing</h2>' in body["html"]
    direct = client.get("/help/sections/user-guide/browsing").json()
    assert direct["anchor"] is None


def test_section_carries_previous_and_next(tmp_path, client_for, plain):
    library = help_content.load_library(_write_docs(tmp_path, {"user-guide": GUIDE}))
    client = client_for(plain, library)
    top = client.get("/help/sections/user-guide").json()
    assert top["id"] == "user-guide"
    assert top["document"] == {"id": "user-guide", "title": "User guide"}
    assert top["previous"] is None
    assert top["next"] == {"id": "user-guide/browsing", "title": "Browsing"}
    last = client.get("/help/sections/user-guide/tabs").json()
    assert last["previous"] == {"id": "user-guide/browsing-1", "title": "Browsing"}
    assert last["next"] is None


# --- Private blocks ----------------------------------------------------------


def test_private_blocks_are_taken_out(tmp_path, client_for, plain):
    text = (
        "# User guide\n\nPublic.\n\n<!-- private -->\nSECRET-ONE\n<!-- /private -->\n\n"
        "## Part\n\nShown.\n\n  <!-- private -->  \nSECRET-TWO\n<!-- /private -->\n"
    )
    library = help_content.load_library(_write_docs(tmp_path, {"user-guide": text}))
    client = client_for(plain, library)
    for path in ("/help/sections/user-guide", "/help/sections/user-guide/part"):
        html = client.get(path).json()["html"]
        assert "SECRET" not in html and "private" not in html
    assert client.get("/help/search", params={"q": "secret"}).json() == {"results": []}


@pytest.mark.parametrize(
    "broken, line",
    [
        ("<!-- private -->\nSECRET\n", 3),
        ("<!-- private -->\n<!-- private -->\nSECRET\n<!-- /private -->\n", 4),
        ("SECRET\n<!-- /private -->\n", 4),
        ("Text <!-- private --> SECRET\n", 3),
    ],
)
def test_document_with_an_invalid_private_block_is_left_out(
    tmp_path, client_for, super_admin, broken, line
):
    docs = {"user-guide": "# User guide\n\n" + broken, "admin-guide": "# Admin\n\nFine.\n"}
    with capture_logs() as logs:
        library = help_content.load_library(_write_docs(tmp_path, docs))
    assert "user-guide" not in library.documents
    assert "admin-guide" in library.documents
    warnings = [e for e in logs if e["event"] == "help.private_block_invalid"]
    assert warnings and warnings[0]["file"] == "user-guide.md"
    assert warnings[0]["line"] == line
    assert warnings[0]["log_level"] == "warning"
    client = client_for(super_admin, library)
    assert client.get("/help/sections/user-guide").status_code == 404
    assert client.get("/help/search", params={"q": "secret"}).json() == {"results": []}


def test_design_decisions_is_never_loaded(tmp_path):
    docs = {
        "design-decisions": "# Design\n\nInternal.\n",
        "admin-guide-full": "# Admin, full\n\nInternal.\n",
        "user-guide": "# U\n",
    }
    library = help_content.load_library(_write_docs(tmp_path, docs))
    assert list(library.documents) == ["user-guide"]


def test_document_starting_at_a_level_two_heading(tmp_path, client_for, plain):
    text = "## First\n\nOne.\n\n## Second\n\nTwo.\n"
    library = help_content.load_library(_write_docs(tmp_path, {"user-guide": text}))
    document = library.documents["user-guide"]
    assert [s.id for s in document.sections] == ["user-guide/first", "user-guide/second"]
    assert document.by_anchor[""] is document.sections[0]
    body = client_for(plain, library).get("/help/sections/user-guide").json()
    assert body["id"] == "user-guide/first"
    assert body["anchor"] is None


def test_missing_docs_folder_gives_an_empty_help(tmp_path, client_for, super_admin):
    with capture_logs() as logs:
        library = help_content.load_library(tmp_path / "nowhere")
    assert [e["event"] for e in logs].count("help.docs_missing") == 1
    client = client_for(super_admin, library)
    assert client.get("/help").json() == {"groups": []}
    assert client.get("/help/sections/user-guide").status_code == 404
    assert client.get("/help/images/a.png").status_code == 404


# --- Audience map --------------------------------------------------------------


def _visible_ids(client) -> set[str]:
    index = client.get("/help").json()
    return {s["id"] for g in index["groups"] for d in g["documents"] for s in d["sections"]}


def test_plain_user_sees_only_what_everyone_sees(client_for, plain, real_library):
    client = client_for(plain, real_library)
    index = client.get("/help").json()
    documents = [d["id"] for g in index["groups"] for d in g["documents"]]
    assert documents == ["user-guide", "troubleshooting"]
    assert [g["label"] for g in index["groups"]] == ["Using PerchTail", "Operation"]
    ids = _visible_ids(client)
    assert "troubleshooting/sign-in-problems" in ids
    assert "troubleshooting/startup-failures" not in ids
    assert "troubleshooting" not in ids
    assert not any(i.startswith("admin-guide") for i in ids)


def test_user_admin_also_sees_the_user_sections(client_for, user_admin, real_library):
    ids = _visible_ids(client_for(user_admin, real_library))
    assert {
        "admin-guide",
        "admin-guide/users",
        "admin-guide/roles-and-capabilities",
        "admin-guide/the-settings-pages",
        "security-model",
        "user-guide/the-viewer",
    } <= ids
    for hidden in (
        "admin-guide/sources",
        "admin-guide/alerts",
        "admin-guide/redaction",
        "admin-guide/email",
        "configuration",
        "source-setup",
        "troubleshooting/startup-failures",
    ):
        assert hidden not in ids


def test_settings_admin_sees_the_settings_sections_of_configuration_only(
    client_for, session, real_library
):
    admin = _user(session, capabilities=[GlobalCapability.manage_system_settings])
    client = client_for(admin, real_library)
    ids = _visible_ids(client)
    assert {"configuration/system-settings", "configuration/settings--agents"} <= ids
    configuration = {i for i in ids if i == "configuration" or i.startswith("configuration/")}
    assert configuration == {"configuration/system-settings", "configuration/settings--agents"}
    # The Help buttons of the system settings pages open deeper headings of
    # that section, and the MFA setup warning too.
    for deeper in (
        "configuration/settings--sign-in-security",
        "configuration/settings--explorer-and-limits",
    ):
        assert client.get(f"/help/sections/{deeper}").status_code == 200, deeper
    for hidden in (
        "configuration",
        "configuration/postgresql",
        "configuration/logging",
        "configuration/settings--redaction",
        "configuration/redaction",
    ):
        assert client.get(f"/help/sections/{hidden}").status_code == 404, hidden
    # Settings → Redaction is for super admins only: it isn't part of the
    # system settings section, by its page nor by search.
    settings = client.get("/help/sections/configuration/system-settings").json()
    assert 'id="redaction"' not in settings["html"]
    assert "REDACTION-SKIPPED" not in settings["html"]
    found = client.get("/help/search", params={"q": "REDACTION-SKIPPED"}).json()["results"]
    assert not [r for r in found if r["id"].startswith("configuration")]
    # Without the capability, still nothing of the configuration.
    other = _user(session, capabilities=[GlobalCapability.manage_users])
    other_client = client_for(other, real_library)
    assert other_client.get("/help/sections/configuration/system-settings").status_code == 404
    assert other_client.get("/help/sections/configuration/settings--agents").status_code == 404


def test_super_admin_sees_everything(client_for, super_admin, real_library):
    client = client_for(super_admin, real_library)
    ids = _visible_ids(client)
    every = {s.id for d in real_library.documents.values() for s in d.sections}
    assert ids == every
    index = client.get("/help").json()
    assert [g["label"] for g in index["groups"]] == list(help_content.GROUPS)
    documents = [d["id"] for g in index["groups"] for d in g["documents"]]
    mapped = [d for d in help_content.HELP_DOCUMENTS if d in real_library.documents]
    assert documents == mapped


def test_any_admin_and_capability_audiences():
    def user_with(capabilities, super_admin=False):
        return User(
            username="x",
            role=Role(name="r", is_super_admin=super_admin, global_capabilities=capabilities),
        )

    plain = user_with([])
    alerts = user_with(["manage_alerts"])
    root = user_with([], super_admin=True)
    assert help_content.can_see(plain, ("everyone",))
    assert not help_content.can_see(plain, ("any_admin",))
    assert help_content.can_see(alerts, ("any_admin",))
    assert help_content.can_see(alerts, ("manage_users", "manage_alerts"))
    assert not help_content.can_see(alerts, ("manage_users",))
    assert not help_content.can_see(alerts, ("super_admin",))
    assert help_content.can_see(root, ("super_admin",))


def test_audience_map_uses_known_values_and_groups():
    for doc_id, audience in help_content.HELP_DOCUMENTS.items():
        assert audience.group in help_content.GROUPS, doc_id
        assert set(audience.default) <= help_content.AUDIENCES, doc_id
        for section_id, values in audience.sections.items():
            assert section_id.startswith(doc_id + "/"), section_id
            assert values and set(values) <= help_content.AUDIENCES, section_id


def test_every_document_has_an_entry_in_the_audience_map(real_library):
    """A new guide in docs/ needs an entry in HELP_DOCUMENTS (app/help.py):
    who may read it and where it sits in the index."""
    assert (
        real_library.unmapped == ()
    ), "Add these documents to HELP_DOCUMENTS in app/help.py: " + ", ".join(real_library.unmapped)


def test_a_new_document_without_an_entry_is_flagged(tmp_path, client_for, plain, super_admin):
    docs = {"user-guide": "# U\n", "brand-new": "# Brand new\n\nText.\n"}
    library = help_content.load_library(_write_docs(tmp_path, docs))
    # What the map test above checks: it would fail on this folder.
    assert library.unmapped == ("brand-new",)
    assert client_for(plain, library).get("/help/sections/brand-new").status_code == 404
    index = client_for(super_admin, library).get("/help").json()
    assert index["groups"][-1]["label"] == "Operation"
    assert index["groups"][-1]["documents"][-1]["id"] == "brand-new"


def test_audience_exceptions_name_real_sections(real_library):
    for doc_id, audience in help_content.HELP_DOCUMENTS.items():
        document = real_library.documents[doc_id]
        ids = {s.id for s in document.sections}
        for section_id in audience.sections:
            assert section_id in ids, f"{section_id} is not a section of {doc_id}.md"


def test_hidden_and_missing_sections_answer_the_same_404(client_for, plain, real_library):
    client = client_for(plain, real_library)
    hidden = client.get("/help/sections/admin-guide/users")
    missing = client.get("/help/sections/admin-guide/no-such-section")
    hidden_doc = client.get("/help/sections/configuration")
    missing_doc = client.get("/help/sections/no-such-doc")
    for response in (hidden, missing, hidden_doc, missing_doc):
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}
    assert client.get("/help/sections/troubleshooting/sign-in-problems").status_code == 200


# --- Rendering -----------------------------------------------------------------

LINKS_GUIDE = """# User guide

- [visible doc](troubleshooting.md#sign-in-problems)
- [visible doc deep](troubleshooting.md#mfa)
- [whole visible doc](user-guide.md)
- [hidden doc](configuration.md)
- [hidden section](troubleshooting.md#startup-failures)
- [code](../backend/app/main.py)
- [readme](../README.md)
- [folder](examples/)
- [same doc](#tabs)
- [missing anchor](#nowhere)
- [external](https://example.com/page)
- [plain http](http://example.com/)
- [script](javascript:alert(1))
- [mail](mailto:someone@example.com)

![Shot](images/screenshot.png) ![Far](https://example.com/x.png) ![Up](../x.png)

<script>alert("x")</script> and <b>bold</b>

| A | B |
|---|---|
| 1 | 2 |

## Tabs

Tabs.
"""

TROUBLESHOOTING = """# Troubleshooting

Top.

## Sign-in problems

### MFA

Codes.

## Startup failures

Boot.
"""


@pytest.fixture()
def links_library(tmp_path):
    docs = {
        "user-guide": LINKS_GUIDE,
        "troubleshooting": TROUBLESHOOTING,
        "configuration": "# Configuration\n\nEnv.\n",
    }
    return help_content.load_library(_write_docs(tmp_path, docs))


def _html(client, path="/help/sections/user-guide"):
    response = client.get(path)
    assert response.status_code == 200
    return response.json()["html"]


def test_links_are_rewritten_for_what_the_user_may_see(client_for, plain, links_library):
    html = _html(client_for(plain, links_library))
    assert '<a href="#/help/troubleshooting/sign-in-problems">visible doc</a>' in html
    assert '<a href="#/help/troubleshooting/mfa">visible doc deep</a>' in html
    assert '<a href="#/help/user-guide">whole visible doc</a>' in html
    assert '<a href="#/help/user-guide/tabs">same doc</a>' in html
    # Hidden, not a help document, missing or another scheme: text only.
    for text in (
        "hidden doc",
        "hidden section",
        "code",
        "readme",
        "folder",
        "missing anchor",
        "plain http",
        "mail",
    ):
        assert re.search(rf"<li>{text}</li>", html), text
    # markdown-it doesn't even make it a link; it stays as escaped text.
    assert 'href="javascript' not in html
    assert "configuration" not in html
    assert "main.py" not in html
    assert (
        '<a href="https://example.com/page" target="_blank" rel="noopener noreferrer">'
        "external</a>" in html
    )


def test_super_admin_gets_the_links_a_plain_user_doesnt(client_for, super_admin, links_library):
    html = _html(client_for(super_admin, links_library))
    assert '<a href="#/help/configuration">hidden doc</a>' in html
    assert '<a href="#/help/troubleshooting/startup-failures">hidden section</a>' in html
    assert re.search(r"<li>code</li>", html)


def test_images_and_embedded_html(client_for, plain, links_library):
    html = _html(client_for(plain, links_library))
    assert '<img src="/help/images/screenshot.png" alt="Shot"' in html
    assert "example.com/x.png" not in html and "../x.png" not in html
    assert "Far" in html and "Up" in html
    assert "<script>" not in html and "<b>" not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html
    assert "&lt;b&gt;bold&lt;/b&gt;" in html
    assert "<table>" in html and "<td>1</td>" in html


# --- Search --------------------------------------------------------------------


SEARCH_DOCS = {
    "user-guide": (
        "# User guide\n\n## Following a file\n\nTail keeps the café log open as it grows.\n\n"
        "## Downloads\n\nDownload a file or a folder as a ZIP. Tail is not involved.\n\n"
        + "".join(f"## Topic {n}\n\nCommon word filler number {n}.\n\n" for n in range(30))
    ),
    "configuration": "# Configuration\n\n## Secret settings\n\nTail café hidden.\n",
}


@pytest.fixture()
def search_library(tmp_path):
    return help_content.load_library(_write_docs(tmp_path, SEARCH_DOCS))


def _search(client, q):
    response = client.get("/help/search", params={"q": q})
    assert response.status_code == 200
    return response.json()["results"]


def test_search_needs_every_word_ignoring_case_and_accents(client_for, plain, search_library):
    client = client_for(plain, search_library)
    results = _search(client, "TAIL Cafe")
    assert [r["id"] for r in results] == ["user-guide/following-a-file"]
    assert results[0] == {
        "id": "user-guide/following-a-file",
        "title": "Following a file",
        "document_title": "User guide",
        "snippet": "Tail keeps the café log open as it grows.",
    }
    assert {r["id"] for r in _search(client, "tail")} == {
        "user-guide/following-a-file",
        "user-guide/downloads",
    }


def test_search_ranks_title_hits_first(client_for, plain, search_library):
    results = _search(client_for(plain, search_library), "download")
    assert results[0]["id"] == "user-guide/downloads"


def test_search_returns_at_most_twenty(client_for, plain, search_library):
    assert len(_search(client_for(plain, search_library), "filler")) == 20


def test_search_only_finds_visible_sections(client_for, plain, super_admin, search_library):
    assert "configuration/secret-settings" not in {
        r["id"] for r in _search(client_for(plain, search_library), "hidden")
    }
    assert [r["id"] for r in _search(client_for(super_admin, search_library), "hidden")] == [
        "configuration/secret-settings"
    ]


def test_search_snippet_is_plain_text_around_the_first_hit(tmp_path, client_for, plain):
    long = "word " * 100 + "**needle** in `code` " + "after " * 100
    library = help_content.load_library(
        _write_docs(tmp_path, {"user-guide": f"# U\n\n## Long\n\n{long}\n"})
    )
    snippet = _search(client_for(plain, library), "needle")[0]["snippet"]
    assert len(snippet) <= 160
    assert "needle in code" in snippet
    assert "*" not in snippet and "`" not in snippet


def test_search_folds_the_text_only_when_the_library_loads(
    client_for, plain, search_library, monkeypatch
):
    calls = []
    real = help_content._folded_with_positions

    def counting(text):
        calls.append(text)
        return real(text)

    monkeypatch.setattr(help_content, "_folded_with_positions", counting)
    client = client_for(plain, search_library)
    first = _search(client, "tail cafe")
    second = _search(client, "tail cafe")
    assert first == second and first
    assert calls == []
    # A library loaded now folds each section once.
    calls.clear()
    library = help_content.load_library(search_library.docs_dir)
    assert len(calls) == sum(len(d.sections) for d in library.documents.values())


@pytest.mark.parametrize("q", ["a", "x" * 101])
def test_search_query_length_is_checked(client_for, plain, search_library, q):
    assert client_for(plain, search_library).get("/help/search", params={"q": q}).status_code == 422


# --- Images --------------------------------------------------------------------


@pytest.fixture()
def image_library(tmp_path):
    docs_dir = _write_docs(tmp_path, {"user-guide": "# U\n"})
    (docs_dir / "images" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (docs_dir / "images" / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (docs_dir / "images" / "notes.txt").write_text("text")
    (docs_dir / "secret.png").write_bytes(b"outside images")
    return help_content.load_library(docs_dir)


def test_images_are_served_with_their_type(client_for, plain, image_library):
    client = client_for(plain, image_library)
    png = client.get("/help/images/shot.png")
    assert png.status_code == 200
    assert png.headers["content-type"] == "image/png"
    assert png.headers["x-content-type-options"] == "nosniff"
    assert png.headers["cache-control"] == "no-store"
    svg = client.get("/help/images/logo.svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert svg.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'"
    # Other answers keep the app's own policy.
    assert "script-src 'self'" in png.headers["content-security-policy"]


@pytest.mark.parametrize(
    "name", ["notes.txt", "missing.png", "..%2Fsecret.png", "shot", "sh%20ot.png", "shot.png.exe"]
)
def test_other_image_names_answer_404(client_for, plain, image_library, name):
    response = client_for(plain, image_library).get(f"/help/images/{name}")
    assert response.status_code == 404


# --- API -----------------------------------------------------------------------


def test_help_answers_are_not_cached(client_for, plain, links_library):
    client = client_for(plain, links_library)
    for path in ("/help", "/help/sections/user-guide", "/help/search?q=tabs"):
        assert client.get(path).headers["cache-control"] == "no-store"


def test_index_shape(client_for, plain, links_library):
    index = client_for(plain, links_library).get("/help").json()
    assert index == {
        "groups": [
            {
                "label": "Using PerchTail",
                "documents": [
                    {
                        "id": "user-guide",
                        "title": "User guide",
                        "sections": [
                            {"id": "user-guide", "title": "User guide"},
                            {"id": "user-guide/tabs", "title": "Tabs"},
                        ],
                    }
                ],
            },
            {
                "label": "Operation",
                "documents": [
                    {
                        "id": "troubleshooting",
                        "title": "Troubleshooting",
                        "sections": [
                            {"id": "troubleshooting/sign-in-problems", "title": "Sign-in problems"}
                        ],
                    }
                ],
            },
        ]
    }


# --- The real docs/ ----------------------------------------------------------


def test_real_docs_load_without_invalid_blocks(real_library):
    assert real_library.invalid == ()
    on_disk = {p.stem for p in REAL_DOCS.glob("*.md")} - help_content.EXCLUDED_DOCUMENTS
    assert set(real_library.documents) == on_disk


def test_real_docs_internal_links_point_at_existing_sections(real_library):
    broken = []
    checked = 0
    for document in real_library.documents.values():
        for section in document.sections:
            for token in section.tokens:
                for child in (token.children or []) if token.type == "inline" else []:
                    if child.type != "link_open":
                        continue
                    href = str(child.attrGet("href") or "")
                    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", href) or href.startswith("//"):
                        continue
                    path, _, fragment = href.partition("#")
                    match = re.fullmatch(r"(?:\./)?([A-Za-z0-9_-]+)\.md", path)
                    target = match.group(1) if match else (document.id if not path else None)
                    if target not in real_library.documents:
                        continue
                    checked += 1
                    if fragment not in real_library.documents[target].by_anchor:
                        broken.append(f"{section.id}: {href}")
    assert checked > 100
    assert not broken, "Links to sections that don't exist:\n" + "\n".join(broken)


def test_real_docs_render_for_a_super_admin(client_for, super_admin, real_library):
    client = client_for(super_admin, real_library)
    for document in real_library.documents.values():
        for section in document.sections:
            path = f"/help/sections/{document.id}"
            if section.anchor:
                path += f"/{section.anchor}"
            response = client.get(path)
            assert response.status_code == 200, path
            assert "<!-- private" not in response.json()["html"]


# --- HELP_DOCS_DIR -------------------------------------------------------------


def test_default_help_docs_dir_prefers_the_repository_docs(tmp_path):
    (tmp_path / "repo" / "docs").mkdir(parents=True)
    assert default_help_docs_dir(tmp_path / "repo", "/app/docs") == str(tmp_path / "repo" / "docs")
    assert default_help_docs_dir(tmp_path / "image", "/app/docs") == "/app/docs"


def test_default_help_docs_dir_finds_this_checkout():
    assert Path(default_help_docs_dir()) == REAL_DOCS
