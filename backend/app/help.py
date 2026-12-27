"""In-app help: the public operator documentation (`HELP_DOCS_DIR`, the
repository's `docs/`) served section by section to signed-in users.

Each Markdown file is read once per process, its private blocks
(`<!-- private -->` ... `<!-- /private -->`) taken out, split at its `##`
headings and rendered with markdown-it-py (CommonMark, tables, no raw HTML).
Who sees which section is decided here, on the server, from the audience map
below and the role of whoever asks; links to what they can't see lose their
link and keep their text. Nothing here reads sources, users' data or the
network."""

from __future__ import annotations

import copy
import itertools
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.auth.models import GlobalCapability, User
from app.logging_config import get_logger

logger = get_logger(__name__)

# Never part of the help (they aren't published either): the internal design
# notes and every *-full.md.
EXCLUDED_DOCUMENTS = frozenset({"design-decisions"})
EXCLUDED_SUFFIX = "-full"

PRIVATE_OPEN = "<!-- private -->"
PRIVATE_CLOSE = "<!-- /private -->"

EVERYONE = "everyone"
SUPER_ADMIN = "super_admin"
ANY_ADMIN = "any_admin"
AUDIENCES = frozenset({EVERYONE, SUPER_ADMIN, ANY_ADMIN, *(c.value for c in GlobalCapability)})

USING = "Using PerchTail"
ADMINISTRATION = "Administration"
SECURITY = "Security"
OPERATION = "Operation"
GROUPS = (USING, ADMINISTRATION, SECURITY, OPERATION)

_USERS = ("manage_users", "manage_roles")
_SOURCES = ("create_source",)
_AUDIT = ("view_audit_log", "view_access_report")
_SYSTEM_SETTINGS = ("manage_system_settings",)


@dataclass(frozen=True)
class DocumentAudience:
    """Where a document sits in the index and who sees it: `default` for
    every section, unless its id (`<doc>/<anchor>`) is in `sections`. Each
    value is a tuple of audiences, any one of which is enough."""

    group: str
    default: tuple[str, ...]
    sections: dict[str, tuple[str, ...]] = field(default_factory=dict)


# The audience map, in index order within each group. A document in
# HELP_DOCS_DIR that isn't here is shown to super admins only, under
# "Operation", and tests/test_help.py fails until it gets an entry.
HELP_DOCUMENTS: dict[str, DocumentAudience] = {
    "user-guide": DocumentAudience(USING, (EVERYONE,)),
    "admin-guide": DocumentAudience(
        ADMINISTRATION,
        (ANY_ADMIN,),
        {
            # Roles and capabilities holds groups and temporary access.
            "admin-guide/roles-and-capabilities": _USERS,
            "admin-guide/users": _USERS,
            "admin-guide/customers-and-folders": _SOURCES,
            "admin-guide/sources": _SOURCES,
            "admin-guide/rules": _SOURCES,
            "admin-guide/agents": _SOURCES,
            "admin-guide/file-name-index": _SOURCES,
            "admin-guide/background-source-checks-and-statuses": _SOURCES,
            "admin-guide/alerts": ("manage_alerts",),
            "admin-guide/audit-log": _AUDIT,
            "admin-guide/access-review": _AUDIT,
            "admin-guide/single-sign-on": ("manage_sso",),
            "admin-guide/severity-indicators": _SYSTEM_SETTINGS,
            # Settings -> Email (and password recovery) is for super admins
            # only (app/api/smtp_settings.py).
            "admin-guide/email": (SUPER_ADMIN,),
            "admin-guide/redaction": (SUPER_ADMIN,),
            # System channels and their subscriptions are super admins' only.
            "admin-guide/system-events": (SUPER_ADMIN,),
        },
    ),
    "source-setup": DocumentAudience(ADMINISTRATION, _SOURCES),
    "agent-service": DocumentAudience(ADMINISTRATION, _SOURCES),
    "bulk-import": DocumentAudience(ADMINISTRATION, _SOURCES),
    "sso-setup": DocumentAudience(ADMINISTRATION, ("manage_sso",)),
    "redaction": DocumentAudience(ADMINISTRATION, (SUPER_ADMIN,)),
    "security-model": DocumentAudience(SECURITY, (ANY_ADMIN,)),
    "audit-events": DocumentAudience(SECURITY, ("view_audit_log",)),
    "data-and-retention": DocumentAudience(SECURITY, (ANY_ADMIN,)),
    "hardening": DocumentAudience(SECURITY, (SUPER_ADMIN,)),
    "credential-key-rotation": DocumentAudience(SECURITY, (SUPER_ADMIN,)),
    "verifying-releases": DocumentAudience(SECURITY, (SUPER_ADMIN,)),
    "configuration": DocumentAudience(
        OPERATION,
        (SUPER_ADMIN,),
        {
            # The settings pages' sections (`### Settings → …` under System
            # settings, and Settings → Agents), which the Help buttons of
            # those pages and the MFA setup warning open, for whoever manages
            # system settings; the environment variables and Settings →
            # Redaction (a section of its own) stay super admin.
            "configuration/system-settings": _SYSTEM_SETTINGS,
            "configuration/settings--agents": _SYSTEM_SETTINGS,
        },
    ),
    "install-from-source": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "upgrade": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "updater": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "backup-and-restore": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "kubernetes": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "monitoring": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "log-shipping": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "sizing": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "high-availability": DocumentAudience(OPERATION, (SUPER_ADMIN,)),
    "troubleshooting": DocumentAudience(
        OPERATION,
        (SUPER_ADMIN,),
        {
            # What anyone sees on screen: sign-in messages, the errors when a
            # file is opened, followed or downloaded, and the FAQ.
            "troubleshooting/sign-in-problems": (EVERYONE,),
            "troubleshooting/server-limits-and-disk-space": (EVERYONE,),
            "troubleshooting/faq": (EVERYONE,),
        },
    ),
}

UNMAPPED_AUDIENCE = DocumentAudience(OPERATION, (SUPER_ADMIN,))

_MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table")

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DOC_LINK = re.compile(r"(?:\./)?([A-Za-z0-9_-]+)\.md")
_IMAGE_LINK = re.compile(r"(?:\./)?images/([A-Za-z0-9._-]+)")
IMAGE_NAME = re.compile(r"[A-Za-z0-9._-]+")
IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "svg": "image/svg+xml",
    "webp": "image/webp",
}
SEARCH_LIMIT = 20
SNIPPET_CHARS = 160


class PrivateBlockError(ValueError):
    def __init__(self, line: int, message: str):
        super().__init__(f"line {line}: {message}")
        self.line = line
        self.message = message


def strip_private(text: str) -> str:
    """The text without its private blocks, by the rules of the public
    export: each marker alone on its line, no nesting, every block closed.
    Raises PrivateBlockError on the first break of those rules."""
    out: list[str] = []
    inside = False
    opened_at = 0
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        stripped = line.strip()
        if stripped == PRIVATE_OPEN:
            if inside:
                raise PrivateBlockError(number, "private block opened inside another")
            inside = True
            opened_at = number
            continue
        if stripped == PRIVATE_CLOSE:
            if not inside:
                raise PrivateBlockError(number, "private block closed without being opened")
            inside = False
            continue
        if PRIVATE_OPEN in line or PRIVATE_CLOSE in line:
            raise PrivateBlockError(number, "private marker must be alone on its line")
        if not inside:
            out.append(line)
    if inside:
        raise PrivateBlockError(opened_at, "private block never closed")
    return re.sub(r"\n{3,}", "\n\n", "".join(out))


def github_anchor(text: str) -> str:
    """The anchor GitHub gives a heading: lower case, punctuation other than
    - and _ dropped, each space a -."""
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def fold(text: str) -> str:
    """Lower case without accents, for search."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _inline_text(children: list[Token] | None) -> str:
    parts: list[str] = []
    for child in children or ():
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
        elif child.type == "image":
            parts.append(_inline_text(child.children))
    return "".join(parts)


def _plain_text(tokens: list[Token]) -> str:
    parts: list[str] = []
    for token in tokens:
        if token.type == "inline":
            parts.append(_inline_text(token.children))
        elif token.type in ("fence", "code_block"):
            parts.append(token.content)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


@dataclass
class Section:
    id: str
    document_id: str
    anchor: str
    title: str
    tokens: list[Token]
    text: str
    # Folded once when the library loads, so a search only looks them up:
    # the title, the text, and for each folded character the index of the
    # character of `text` it came from (for the snippet).
    folded_title: str = field(init=False, repr=False)
    folded_text: str = field(init=False, repr=False)
    positions: list[int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.folded_title = fold(self.title)
        self.folded_text, self.positions = _folded_with_positions(self.text)


@dataclass
class Document:
    id: str
    title: str
    audience: DocumentAudience
    sections: list[Section]
    # Every heading's anchor (h1 to h6) to the section that holds it; "" is
    # the top section.
    by_anchor: dict[str, Section]
    env: dict

    def audience_of(self, section: Section) -> tuple[str, ...]:
        return self.audience.sections.get(section.id, self.audience.default)


@dataclass
class HelpLibrary:
    docs_dir: Path | None
    # In index order: by group, then the map's order.
    documents: dict[str, Document]
    unmapped: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()


def parse_document(doc_id: str, text: str, audience: DocumentAudience) -> Document:
    env: dict = {}
    tokens = _MARKDOWN.parse(text, env)
    seen: set[str] = set()
    # Index of each level-0 h2's heading_open, where a section starts.
    starts: list[int] = []
    anchors_at: dict[int, str] = {}
    doc_title = ""
    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        title = _inline_text(tokens[index + 1].children)
        base = github_anchor(title)
        anchor = base
        counter = 0
        while anchor in seen:
            counter += 1
            anchor = f"{base}-{counter}"
        seen.add(anchor)
        token.attrSet("id", anchor)
        anchors_at[index] = anchor
        if token.tag == "h1" and token.level == 0 and not doc_title:
            doc_title = title.strip()
        if token.tag == "h2" and token.level == 0:
            starts.append(index)
    doc_title = doc_title or doc_id

    sections: list[Section] = []
    by_anchor: dict[str, Section] = {}
    bounds = [0, *starts, len(tokens)]
    for begin, end in itertools.pairwise(bounds):
        chunk = tokens[begin:end]
        if not chunk:
            continue
        top = begin == 0 and begin not in starts
        if top:
            anchor, title, body = "", doc_title, chunk
        else:
            anchor = anchors_at[begin]
            title = _inline_text(tokens[begin + 1].children).strip()
            body = chunk[3:]
        section = Section(
            id=f"{doc_id}/{anchor}" if anchor else doc_id,
            document_id=doc_id,
            anchor=anchor,
            title=title,
            tokens=chunk,
            text=_plain_text(body),
        )
        sections.append(section)
        for offset in range(len(chunk)):
            held = anchors_at.get(begin + offset)
            if held:
                by_anchor.setdefault(held, section)
        if top:
            by_anchor[""] = section
    # A document that starts straight at a ## has no top section: its first
    # section answers for the document itself.
    if sections and "" not in by_anchor:
        by_anchor[""] = sections[0]
    return Document(doc_id, doc_title, audience, sections, by_anchor, env)


def load_library(docs_dir: Path | None) -> HelpLibrary:
    """Reads every HELP_DOCS_DIR/*.md but the excluded ones. A document with
    an invalid private block is left out whole; without a readable folder
    the help is empty."""
    if docs_dir is None:
        logger.warning("help.docs_missing", path=None)
        return HelpLibrary(None, {})
    try:
        paths = sorted(p for p in docs_dir.glob("*.md") if p.is_file())
    except OSError:
        paths = None
    if paths is None or not docs_dir.is_dir():
        logger.warning("help.docs_missing", path=str(docs_dir))
        return HelpLibrary(None, {})

    parsed: dict[str, Document] = {}
    invalid: list[str] = []
    for path in paths:
        doc_id = path.stem
        if doc_id in EXCLUDED_DOCUMENTS or doc_id.endswith(EXCLUDED_SUFFIX):
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("help.document_unreadable", file=path.name, error=type(exc).__name__)
            invalid.append(doc_id)
            continue
        try:
            text = strip_private(raw)
        except PrivateBlockError as exc:
            logger.warning(
                "help.private_block_invalid", file=path.name, line=exc.line, reason=exc.message
            )
            invalid.append(doc_id)
            continue
        audience = HELP_DOCUMENTS.get(doc_id, UNMAPPED_AUDIENCE)
        parsed[doc_id] = parse_document(doc_id, text, audience)

    unmapped = tuple(sorted(d for d in parsed if d not in HELP_DOCUMENTS))
    ordered: dict[str, Document] = {}
    for group in GROUPS:
        for doc_id, audience in HELP_DOCUMENTS.items():
            if audience.group == group and doc_id in parsed:
                ordered[doc_id] = parsed[doc_id]
        if group == UNMAPPED_AUDIENCE.group:
            for doc_id in unmapped:
                ordered[doc_id] = parsed[doc_id]
    return HelpLibrary(docs_dir, ordered, unmapped, tuple(invalid))


_library: HelpLibrary | None = None
_library_lock = threading.Lock()


def get_help_library() -> HelpLibrary:
    """The documentation, read once per process."""
    global _library
    if _library is None:
        with _library_lock:
            if _library is None:
                from app.config import get_settings

                raw = get_settings().help_docs_dir.strip()
                _library = load_library(Path(raw) if raw else None)
    return _library


def reset_help_library() -> None:
    global _library
    with _library_lock:
        _library = None


def can_see(user: User, audiences: tuple[str, ...]) -> bool:
    role = user.role
    if role is not None and role.is_super_admin:
        return True
    if EVERYONE in audiences:
        return True
    held = {str(c) for c in (role.global_capabilities if role is not None else None) or ()}
    for audience in audiences:
        if audience == ANY_ADMIN and held:
            return True
        if audience in held:
            return True
    return False


def visible_sections(document: Document, user: User) -> list[Section]:
    return [s for s in document.sections if can_see(user, document.audience_of(s))]


def find_section(library: HelpLibrary, user: User, doc_id: str, anchor: str = "") -> Section | None:
    """The visible section holding `anchor` in `doc_id`, or None (missing
    and hidden alike)."""
    document = library.documents.get(doc_id)
    if document is None:
        return None
    section = document.by_anchor.get(anchor)
    if section is None or not can_see(user, document.audience_of(section)):
        return None
    return section


def _rewrite_href(
    href: str, library: HelpLibrary, document: Document, user: User
) -> tuple[str, dict[str, str]] | None:
    if _SCHEME.match(href):
        if href[:8].lower() == "https://":
            return href, {"target": "_blank", "rel": "noopener noreferrer"}
        return None
    if href.startswith("//"):
        return None
    path, _, fragment = href.partition("#")
    if path:
        match = _DOC_LINK.fullmatch(path)
        if match is None:
            return None
        target = match.group(1)
    else:
        target = document.id
    anchor = unquote(fragment)
    if find_section(library, user, target, anchor) is None:
        return None
    route = f"#/help/{target}"
    if anchor:
        route += "/" + quote(anchor, safe="-_")
    return route, {}


def _image_src(src: str) -> str | None:
    match = _IMAGE_LINK.fullmatch(src)
    if match is None:
        return None
    name = match.group(1)
    if name.rsplit(".", 1)[-1].lower() not in IMAGE_TYPES or "." not in name:
        return None
    return f"/help/images/{name}"


def _rewrite_inline(
    children: list[Token], library: HelpLibrary, document: Document, user: User
) -> list[Token]:
    out: list[Token] = []
    kept: list[bool] = []
    for child in children:
        if child.type == "link_open":
            rewritten = _rewrite_href(child.attrGet("href") or "", library, document, user)
            if rewritten is None:
                kept.append(False)
                continue
            href, extra = rewritten
            child.attrSet("href", href)
            for name, value in extra.items():
                child.attrSet(name, value)
            kept.append(True)
            out.append(child)
        elif child.type == "link_close":
            if kept.pop() if kept else True:
                out.append(child)
        elif child.type == "image":
            src = _image_src(str(child.attrGet("src") or ""))
            if src is None:
                text = Token("text", "", 0)
                text.content = _inline_text(child.children)
                out.append(text)
            else:
                child.attrSet("src", src)
                out.append(child)
        else:
            out.append(child)
    return out


def render_section(library: HelpLibrary, section: Section, user: User) -> str:
    """The section as HTML for this user: links to what they can't see, to
    files that aren't help documents and in schemes other than https lose
    their link; images other than docs/images/ keep only their text."""
    document = library.documents[section.document_id]
    tokens = copy.deepcopy(section.tokens)
    for token in tokens:
        if token.type == "inline" and token.children:
            token.children = _rewrite_inline(token.children, library, document, user)
    return _MARKDOWN.renderer.render(tokens, _MARKDOWN.options, document.env)


def neighbours(
    library: HelpLibrary, section: Section, user: User
) -> tuple[Section | None, Section | None]:
    visible = visible_sections(library.documents[section.document_id], user)
    index = next(i for i, s in enumerate(visible) if s is section)
    previous = visible[index - 1] if index > 0 else None
    following = visible[index + 1] if index + 1 < len(visible) else None
    return previous, following


@dataclass(frozen=True)
class SearchHit:
    section: Section
    document: Document
    snippet: str


def _folded_with_positions(text: str) -> tuple[str, list[int]]:
    """The folded text and, for each of its characters, the index of the
    character of `text` it came from."""
    folded: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        piece = fold(char)
        folded.append(piece)
        positions.extend([index] * len(piece))
    return "".join(folded), positions


def _snippet(text: str, start: int | None) -> str:
    if start is None or start < SNIPPET_CHARS // 3:
        begin = 0
    else:
        begin = start - SNIPPET_CHARS // 3
        space = text.find(" ", begin, start)
        if space != -1:
            begin = space + 1
    piece = text[begin : begin + SNIPPET_CHARS]
    if begin + SNIPPET_CHARS < len(text):
        cut = piece.rfind(" ")
        if cut > SNIPPET_CHARS // 2:
            piece = piece[:cut]
    return piece.strip()


def search(library: HelpLibrary, user: User, query: str) -> list[SearchHit]:
    """Sections the user can see whose title or text holds every word of
    the query, ignoring case and accents; a word in the title weighs more
    than in the text."""
    words = [w for w in fold(query).split() if w]
    if not words:
        return []
    scored: list[tuple[int, int, SearchHit]] = []
    order = 0
    for document in library.documents.values():
        for section in visible_sections(document, user):
            order += 1
            title = section.folded_title
            folded, positions = section.folded_text, section.positions
            score = 0
            first: int | None = None
            for word in words:
                in_title = word in title
                at = folded.find(word)
                if not in_title and at == -1:
                    break
                score += (10 if in_title else 0) + min(folded.count(word), 5)
                if at != -1:
                    origin = positions[at]
                    first = origin if first is None else min(first, origin)
            else:
                hit = SearchHit(section, document, _snippet(section.text, first))
                scored.append((-score, order, hit))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [hit for _, _, hit in scored[:SEARCH_LIMIT]]


def image_path(library: HelpLibrary, name: str) -> tuple[Path, str] | None:
    """The file of docs/images/ named `name` and its media type, or None
    for a name that isn't a plain image file name or a file that isn't
    there."""
    if library.docs_dir is None or IMAGE_NAME.fullmatch(name) is None or "." not in name:
        return None
    media_type = IMAGE_TYPES.get(name.rsplit(".", 1)[1].lower())
    if media_type is None:
        return None
    path = library.docs_dir / "images" / name
    if not path.is_file():
        return None
    return path, media_type
