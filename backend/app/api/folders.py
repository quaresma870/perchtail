from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, select

from app.alerts import drop_scoped_alerts
from app.api.auth import get_current_active_user
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.auth.models import Capability, GlobalCapability, ScopeType, User
from app.auth.rbac import (
    concealed,
    customer_in_reach,
    delete_scope_grants,
    folder_in_reach,
    holds_capability_at,
    move_keeps_access_within,
    org_reach,
    require_any_global_capability,
    require_global_capability,
)
from app.db import get_session
from app.models import Customer, Folder, Source

router = APIRouter(prefix="/folders", tags=["folders"], route_class=ReleasingRoute)

require_manage = require_global_capability(GlobalCapability.create_source, get_current_active_user)
# The list also backs the role editor (see api/customers.py).
require_list = require_any_global_capability(
    (GlobalCapability.create_source, GlobalCapability.manage_roles), get_current_active_user
)

FOLDER_NOT_FOUND = "Folder not found"
PARENT_NOT_FOUND = "Parent folder not found"


class FolderPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    customer_id: int
    parent_folder_id: int | None


class FolderCreate(BaseModel):
    name: str
    customer_id: int
    parent_folder_id: int | None = None


class FolderUpdate(BaseModel):
    name: str | None = None
    parent_folder_id: int | None = None


def _get_customer_or_404(session: Session, user: User, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")
    if not customer_in_reach(session, user, customer_id):
        raise concealed("Customer not found", reason="customer_out_of_reach", user=user)
    return customer


def _get_folder_or_404(session: Session, user: User, folder_id: int) -> Folder:
    """The folder, if it exists and the caller's grants reach it
    (rbac.org_reach). One outside their reach answers exactly like one that
    doesn't exist."""
    folder = session.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=FOLDER_NOT_FOUND)
    if not folder_in_reach(session, user, folder_id):
        raise concealed(FOLDER_NOT_FOUND, reason="folder_out_of_reach", user=user)
    return folder


def _validate_parent(
    session: Session,
    user: User,
    *,
    customer_id: int,
    parent_folder_id: int | None,
    folder_id: int | None,
) -> None:
    if parent_folder_id is None:
        return
    parent = session.get(Folder, parent_folder_id)
    if parent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=PARENT_NOT_FOUND)
    if not folder_in_reach(session, user, parent_folder_id):
        raise concealed(PARENT_NOT_FOUND, reason="folder_out_of_reach", user=user)
    if parent.customer_id != customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A folder can only nest under a folder of the same customer",
        )
    # Prevent a folder becoming its own ancestor when moving.
    walk = parent
    while walk is not None:
        if folder_id is not None and walk.id == folder_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot move a folder under its own descendant",
            )
        walk = session.get(Folder, walk.parent_folder_id) if walk.parent_folder_id else None


MANAGE_FOLDER_REFUSED = (
    "You need manage sources on this folder (and where you're moving it) to change it."
)
CREATE_FOLDER_REFUSED = "You need manage sources where you're adding this folder."


def _holds_manage_source_at(
    session: Session, user: User, *, customer_id: int, folder_id: int | None
) -> bool:
    return holds_capability_at(
        session,
        user,
        folder_id=folder_id,
        customer_id=customer_id,
        capability=Capability.manage_source,
    )


def _require_manage_source_at(
    session: Session, user: User, *, customer_id: int, folder_id: int | None
) -> None:
    """Moving or deleting a folder needs manage_source on it, and moving it
    also needs manage_source where it goes (the new parent folder, or the
    customer for its root): sources inherit the grants of the folders above
    them, so create_source alone would otherwise let a role pull a folder it
    can't reach under one it can, and read its sources."""
    if not _holds_manage_source_at(session, user, customer_id=customer_id, folder_id=folder_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=MANAGE_FOLDER_REFUSED)


@router.get("", response_model=list[FolderPublic])
def list_folders(
    customer_id: int | None = None,
    user: User = Depends(require_list),
    session: Session = Depends(get_session),
):
    """Every folder for a super admin; for anyone else, the folders their
    role's grants reach (rbac.org_reach)."""
    query = select(Folder)
    if customer_id is not None:
        query = query.where(Folder.customer_id == customer_id)
    folders = session.exec(query).all()
    reach = org_reach(session, user)
    if reach is None:
        return folders
    return [folder for folder in folders if folder.id in reach.folder_ids]


@router.post("", response_model=FolderPublic, status_code=status.HTTP_201_CREATED)
def create_folder(
    payload: FolderCreate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    _get_customer_or_404(session, user, payload.customer_id)
    _validate_parent(
        session,
        user,
        customer_id=payload.customer_id,
        parent_folder_id=payload.parent_folder_id,
        folder_id=None,
    )
    # Adding a folder needs manage_source where it goes (its parent folder,
    # or the customer for a top-level one), like adding a source.
    if not _holds_manage_source_at(
        session, user, customer_id=payload.customer_id, folder_id=payload.parent_folder_id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CREATE_FOLDER_REFUSED)

    folder = Folder(
        name=payload.name,
        customer_id=payload.customer_id,
        parent_folder_id=payload.parent_folder_id,
    )
    session.add(folder)
    session.flush()
    record_audit_event(
        session,
        user_id=user.id,
        action="folder.create",
        target_type="folder",
        target_id=folder.id,
        metadata={"name": folder.name, "customer_id": folder.customer_id},
    )
    session.commit()
    session.refresh(folder)
    return folder


@router.patch("/{folder_id}", response_model=FolderPublic)
def update_folder(
    folder_id: int,
    payload: FolderUpdate,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    folder = _get_folder_or_404(session, user, folder_id)

    # Checked before anything changes: a refusal leaves the folder as it was.
    if payload.name is not None:
        # Renaming, like moving and deleting, needs manage_source on it.
        _require_manage_source_at(
            session, user, customer_id=folder.customer_id, folder_id=folder.id
        )

    if (
        "parent_folder_id" in payload.model_fields_set
        and payload.parent_folder_id != folder.parent_folder_id
    ):
        _require_manage_source_at(
            session, user, customer_id=folder.customer_id, folder_id=folder.id
        )
        _validate_parent(
            session,
            user,
            customer_id=folder.customer_id,
            parent_folder_id=payload.parent_folder_id,
            folder_id=folder.id,
        )
        _require_manage_source_at(
            session, user, customer_id=folder.customer_id, folder_id=payload.parent_folder_id
        )
        # Nor may the move give the mover more on the folder than they have
        # where it is now.
        if not move_keeps_access_within(
            session,
            user,
            scope_type=ScopeType.folder,
            scope_id=folder.id,
            from_folder_id=folder.parent_folder_id,
            from_customer_id=folder.customer_id,
            to_folder_id=payload.parent_folder_id,
            to_customer_id=folder.customer_id,
        ):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=MANAGE_FOLDER_REFUSED)
        folder.parent_folder_id = payload.parent_folder_id

    if payload.name is not None:
        folder.name = payload.name

    session.add(folder)
    record_audit_event(
        session,
        user_id=user.id,
        action="folder.update",
        target_type="folder",
        target_id=folder.id,
    )
    session.commit()
    session.refresh(folder)
    return folder


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_folder(
    folder_id: int,
    user: User = Depends(require_manage),
    session: Session = Depends(get_session),
):
    folder = _get_folder_or_404(session, user, folder_id)
    _require_manage_source_at(session, user, customer_id=folder.customer_id, folder_id=folder.id)

    has_children = session.exec(select(Folder).where(Folder.parent_folder_id == folder_id)).first()
    has_sources = session.exec(select(Source).where(Source.folder_id == folder_id)).first()
    if has_children or has_sources:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Folder still has sub-folders or sources; remove them first",
        )

    delete_scope_grants(session, ScopeType.folder, folder_id, actor_user_id=user.id)
    drop_scoped_alerts(session, folder_id=folder_id)
    session.delete(folder)
    record_audit_event(
        session,
        user_id=user.id,
        action="folder.delete",
        target_type="folder",
        target_id=folder_id,
    )
    session.commit()
