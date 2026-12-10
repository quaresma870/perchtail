"""In-app help (app/help.py): the index, one section, search and the guides'
images, for any signed-in user, each filtered to what their role may see.

No connector slot and no audit entry, like /open-progress: they read only
the documentation shipped with PerchTail. A section that doesn't exist and
one the user can't see answer the same 404."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app import help as help_content
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.auth.models import User

router = APIRouter(prefix="/help", tags=["help"], route_class=ReleasingRoute)

# Only for the SVG images: no script, nothing loaded, should one be opened
# on its own.
SVG_CONTENT_SECURITY_POLICY = "default-src 'none'; style-src 'unsafe-inline'"


class SectionRef(BaseModel):
    id: str
    title: str


class IndexDocument(BaseModel):
    id: str
    title: str
    sections: list[SectionRef]


class IndexGroup(BaseModel):
    label: str
    documents: list[IndexDocument]


class HelpIndex(BaseModel):
    groups: list[IndexGroup]


class DocumentRef(BaseModel):
    id: str
    title: str


class HelpSection(BaseModel):
    id: str
    document: DocumentRef
    title: str
    html: str
    anchor: str | None
    previous: SectionRef | None
    next: SectionRef | None


class SearchResult(BaseModel):
    id: str
    title: str
    document_title: str
    snippet: str


class SearchResults(BaseModel):
    results: list[SearchResult]


def help_library() -> help_content.HelpLibrary:
    return help_content.get_help_library()


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not Found")


def _ref(section: help_content.Section | None) -> SectionRef | None:
    return None if section is None else SectionRef(id=section.id, title=section.title)


@router.get("", response_model=HelpIndex)
def help_index(
    user: User = Depends(get_current_active_user),
    library: help_content.HelpLibrary = Depends(help_library),
) -> HelpIndex:
    """What the user may read, by group, document and section."""
    groups: list[IndexGroup] = []
    for label in help_content.GROUPS:
        documents = []
        for document in library.documents.values():
            if document.audience.group != label:
                continue
            sections = help_content.visible_sections(document, user)
            if sections:
                documents.append(
                    IndexDocument(
                        id=document.id,
                        title=document.title,
                        sections=[SectionRef(id=s.id, title=s.title) for s in sections],
                    )
                )
        if documents:
            groups.append(IndexGroup(label=label, documents=documents))
    return HelpIndex(groups=groups)


def _section(library: help_content.HelpLibrary, user: User, doc: str, anchor: str) -> HelpSection:
    section = help_content.find_section(library, user, doc, anchor)
    if section is None:
        raise _not_found()
    document = library.documents[doc]
    previous, following = help_content.neighbours(library, section, user)
    return HelpSection(
        id=section.id,
        document=DocumentRef(id=document.id, title=document.title),
        title=section.title,
        html=help_content.render_section(library, section, user),
        anchor=anchor if anchor and anchor != section.anchor else None,
        previous=_ref(previous),
        next=_ref(following),
    )


@router.get("/sections/{doc}", response_model=HelpSection)
def help_document(
    doc: str,
    user: User = Depends(get_current_active_user),
    library: help_content.HelpLibrary = Depends(help_library),
) -> HelpSection:
    """A document's top section (its title and what comes before its first
    `##`)."""
    return _section(library, user, doc, "")


@router.get("/sections/{doc}/{anchor}", response_model=HelpSection)
def help_section(
    doc: str,
    anchor: str,
    user: User = Depends(get_current_active_user),
    library: help_content.HelpLibrary = Depends(help_library),
) -> HelpSection:
    """The `##` section holding the heading `anchor`; for a deeper heading,
    `anchor` names it."""
    return _section(library, user, doc, anchor)


@router.get("/search", response_model=SearchResults)
def help_search(
    q: str = Query(min_length=2, max_length=100),
    user: User = Depends(get_current_active_user),
    library: help_content.HelpLibrary = Depends(help_library),
) -> SearchResults:
    """Up to 20 visible sections holding every word of `q`."""
    return SearchResults(
        results=[
            SearchResult(
                id=hit.section.id,
                title=hit.section.title,
                document_title=hit.document.title,
                snippet=hit.snippet,
            )
            for hit in help_content.search(library, user, q)
        ]
    )


@router.get("/images/{name}", response_class=FileResponse)
def help_image(
    name: str,
    user: User = Depends(get_current_active_user),
    library: help_content.HelpLibrary = Depends(help_library),
) -> FileResponse:
    """An image of the guides (docs/images/)."""
    found = help_content.image_path(library, name)
    if found is None:
        raise _not_found()
    path, media_type = found
    headers = {"Cache-Control": "no-store"}
    if media_type == "image/svg+xml":
        headers["Content-Security-Policy"] = SVG_CONTENT_SECURITY_POLICY
    return FileResponse(path, media_type=media_type, headers=headers)
