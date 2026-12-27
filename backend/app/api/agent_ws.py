import asyncio
import hashlib
import re
from dataclasses import dataclass

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from sqlmodel import Session, select
from starlette.websockets import WebSocketDisconnected

from app import agent_registry as registry_module
from app import maintenance
from app.agent_registry import AgentRegistry, get_agent_registry
from app.agent_upgrades import agent_connected, binary_path, on_agent_message
from app.api.routing import ReleasingRoute
from app.audit import record_audit_event
from app.db import end_transaction, get_session
from app.logging_config import get_logger
from app.models import Protocol, Source
from app.timeutils import utcnow

logger = get_logger(__name__)

router = APIRouter(tags=["agent"], route_class=ReleasingRoute)

_MAINTENANCE_REASON = "maintenance"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _bearer(value: str) -> str:
    return value[7:] if value.lower().startswith("bearer ") else ""


def _agent_source(session: Session, token: str) -> Source | None:
    """The enabled agent source `token` belongs to, or None."""
    if not token:
        return None
    source = session.exec(
        select(Source).where(
            Source.protocol == Protocol.agent, Source.agent_token_hash == _hash_token(token)
        )
    ).first()
    return source if source is not None and source.enabled else None


AGENT_OS_HEADER = "x-perchtail-agent-os"
_AGENT_OS_RE = re.compile(r"^[a-z0-9]{1,16}$")


def _reported_os(websocket: WebSocket) -> str | None:
    """The agent's OS from its connect header, or None when absent
    (an agent older than 0.5.1) or not a plain GOOS name."""
    value = websocket.headers.get(AGENT_OS_HEADER, "").strip().lower()
    return value if _AGENT_OS_RE.match(value) else None


AGENT_VERSION_HEADER = "x-perchtail-agent-version"
_AGENT_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$")


def _reported_version(websocket: WebSocket) -> str | None:
    """The agent's version from its connect header, or None when
    absent (an agent older than 0.6) or not a plain version string."""
    value = websocket.headers.get(AGENT_VERSION_HEADER, "").strip()
    return value if _AGENT_VERSION_RE.match(value) else None


AGENT_FEATURES_HEADER = "x-perchtail-agent-features"
_AGENT_FEATURE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}/[0-9]{1,4}$")
_MAX_AGENT_FEATURES = 16


def _reported_features(websocket: WebSocket) -> frozenset[str]:
    """What the agent says it can do, from its connect header:
    a comma-separated list such as `redaction/1`. Empty when absent (an
    agent older than 0.7); anything that isn't a plain `name/version` is
    ignored, so a feature is only ever used when it was announced as one."""
    raw = websocket.headers.get(AGENT_FEATURES_HEADER, "")
    features = (item.strip().lower() for item in raw.split(",")[:_MAX_AGENT_FEATURES])
    return frozenset(item for item in features if _AGENT_FEATURE_RE.match(item))


async def _close_replaced(websocket: WebSocket, source_id: int) -> None:
    """Closes a connection a newer one for the same source replaced. Called
    with no write transaction open, since it may wait on the old peer."""
    try:
        await websocket.close(
            code=status.WS_1000_NORMAL_CLOSURE,
            reason="replaced by a newer connection for this source",
        )
    except Exception as exc:  # noqa: BLE001 - it may already be gone
        logger.debug("agent.replaced_close_failed", source_id=source_id, error=str(exc))


def _authorize(session: Session, token: str) -> Source | None:
    """The source `token` connects to, or None. Ends its read transaction,
    keeping the source it loaded. Run off the event loop."""
    try:
        return _agent_source(session, token)
    finally:
        end_transaction(session)


@dataclass(frozen=True)
class _Reported:
    """What the agent said about itself on connecting, read from its
    headers on the event loop (no I/O) and recorded in a worker thread."""

    os: str | None
    version: str | None
    features: frozenset[str]
    address: str | None


def _record_connection(session: Session, source: Source, reported: _Reported) -> int:
    """Records what the agent reported (last seen, OS, version, features)
    and the portal upgrade this reconnect ends, in one transaction, before
    the connection is registered. The source's id."""
    source_id = source.id
    source.agent_last_seen_at = utcnow()
    if reported.os is not None and reported.os != source.agent_os:
        logger.info(
            "agent.os_reported",
            source_id=source_id,
            agent_os=reported.os,
            previous=source.agent_os,
        )
        source.agent_os = reported.os
    # Unlike the OS, a missing version is recorded too: an agent replaced by
    # one older than 0.6 mustn't keep showing the newer version.
    if reported.version != source.agent_version:
        logger.info(
            "agent.version_reported",
            source_id=source_id,
            agent_version=reported.version,
            previous=source.agent_version,
        )
        source.agent_version = reported.version
    # Recorded for the UI only, missing included (an older agent replacing
    # a newer one); requests go by the live connection's features.
    agent_features = ",".join(sorted(reported.features)) or None
    if agent_features != source.agent_features:
        logger.info(
            "agent.features_reported",
            source_id=source_id,
            agent_features=agent_features,
            previous=source.agent_features,
        )
        source.agent_features = agent_features
    session.add(source)
    # An upgrade from the portal ends with the agent coming back:
    # with the new version, it worked. Committed with the version.
    try:
        agent_connected(session, source_id, reported.version)
    except Exception as exc:  # noqa: BLE001 - never refuse the agent over it
        logger.error("agent.upgrade_update_failed", source_id=source_id, error=str(exc))
    session.commit()
    return source_id


def _confirm_registration(
    session: Session,
    source_id: int,
    token: str,
    address: str | None,
    replaced_address: str | None,
    was_replaced: bool,
) -> bool:
    """Once the connection is registered: audits the connection it
    replaced, if any, then checks the token again. Whether the connection
    may stay.

    The token was checked before accept() and register(). A token
    regenerated, or the source disabled or deleted, in between closed
    whatever was registered then -- not this socket, which registered
    after. Checking again once it's registered means a change committed
    from then on finds it and closes it (registry.disconnect)."""
    if was_replaced:
        # Usually the same agent reconnecting before its old socket was
        # noticed as dead; possibly a second agent with the same token.
        record_audit_event(
            session,
            user_id=None,
            action="agent.connection_replaced",
            target_type="source",
            target_id=source_id,
            metadata={"previous_address": replaced_address, "address": address},
        )
        session.commit()
    current = session.exec(
        select(Source.agent_token_hash, Source.enabled).where(Source.id == source_id)
    ).first()
    # End the read transaction: the session lives as long as the socket.
    session.rollback()
    return current is not None and current[0] == _hash_token(token) and bool(current[1])


@router.websocket("/agent/connect")
async def agent_connect(websocket: WebSocket, session: Session = Depends(get_session)):
    """The push-agent's persistent connection (Protocol.agent — see
    app/models.py and app/agent_registry.py). Auth is a bearer token
    generated via POST /sources/{id}/agent-token, matched against its
    stored hash — there's no admin session/cookie involved since this is a
    machine-to-machine connection from a server that may have no browser at
    all.

    The database work runs in worker threads, one step at a time
    (`_authorize`, `_record_connection`, `_confirm_registration`), never on
    the event loop: waiting there for a pooled connection, up to the pool
    timeout when the pool is full, would stop every request, WebSocket and
    agent keepalive the loop serves, and agents missing their keepalive
    would reconnect and wait the same way.

    While maintenance is on (app/maintenance.py), manual or upgrade, the
    handshake is refused with 1013 (try again later) before anything is
    read or written, and a connection made before it was turned on is
    closed the same way within a second; the agent reconnects on its own
    once it is off."""
    if await asyncio.to_thread(maintenance.state.is_active):
        await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER, reason=_MAINTENANCE_REASON)
        return
    token = _bearer(websocket.headers.get("authorization", ""))
    source = await asyncio.to_thread(_authorize, session, token)
    if source is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    registry = get_agent_registry()
    reported = _Reported(
        os=_reported_os(websocket),
        version=_reported_version(websocket),
        features=_reported_features(websocket),
        # The client's address as resolved behind trusted proxies
        # (app/request_context.py).
        address=websocket.client.host if websocket.client else None,
    )
    bind = session.get_bind()
    source_id = await asyncio.to_thread(_record_connection, session, source, reported)
    # The socket stays open for as long as the agent runs, and so does this
    # request's session. The commit handed its database connection back to
    # the pool; reading `source` again would expire-reload it and keep a
    # connection checked out until the agent disconnects, so a few dozen
    # agents would hold the whole pool and every other request would wait.
    # Only source_id is used from here on.
    del source
    replaced = registry.register(source_id, websocket, reported.features, reported.address)
    try:
        allowed = await asyncio.to_thread(
            _confirm_registration,
            session,
            source_id,
            token,
            reported.address,
            replaced.address if replaced is not None else None,
            replaced is not None,
        )
    except Exception:
        # No connection from the pool in time, say: this socket mustn't stay
        # registered with nothing reading it, nor the one it replaced open.
        registry.unregister(source_id, websocket)
        if replaced is not None:
            await _close_replaced(replaced.websocket, source_id)
        raise
    if replaced is not None:
        # Close the superseded socket so a half-dead connection doesn't
        # linger; its own receive loop then ends, and its unregister below
        # is a no-op because it is no longer the registered connection.
        # Only after the commit: the audit row above holds SQLite's write
        # lock until then, and closing may wait for the old peer.
        await _close_replaced(replaced.websocket, source_id)
    if not allowed:
        registry.unregister(source_id, websocket)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # The receive loop and the keepalive run side by side: when the
    # agent goes silent the keepalive ends first, and the socket is closed
    # here rather than left to a TCP timeout that may never come.
    receiving = asyncio.create_task(_receive(websocket, registry, bind, source_id))
    watching = asyncio.create_task(
        registry.watch(
            source_id,
            websocket,
            interval=registry_module.AGENT_PING_INTERVAL_SECONDS,
            dead_after=registry_module.AGENT_DEAD_AFTER_SECONDS,
        )
    )
    in_maintenance = asyncio.create_task(_until_maintenance())
    try:
        done, _ = await asyncio.wait(
            {receiving, watching, in_maintenance}, return_when=asyncio.FIRST_COMPLETED
        )
        if receiving in done:
            receiving.result()  # anything but a disconnect is raised as before
        elif in_maintenance in done:
            receiving.cancel()
            try:
                await asyncio.wait_for(
                    websocket.close(
                        code=status.WS_1013_TRY_AGAIN_LATER, reason=_MAINTENANCE_REASON
                    ),
                    timeout=5,
                )
            except Exception as exc:  # noqa: BLE001 - it is being dropped anyway
                logger.debug("agent.maintenance_close_failed", source_id=source_id, error=str(exc))
        elif watching.result():
            receiving.cancel()
            try:
                await asyncio.wait_for(
                    websocket.close(
                        code=status.WS_1001_GOING_AWAY, reason="no answer from the agent"
                    ),
                    timeout=5,
                )
            except Exception as exc:  # noqa: BLE001 - the connection is dead anyway
                logger.debug("agent.dead_close_failed", source_id=source_id, error=str(exc))
    finally:
        receiving.cancel()
        watching.cancel()
        in_maintenance.cancel()
        registry.unregister(source_id, websocket)


async def _until_maintenance() -> None:
    """Returns once maintenance is on, checked every second (the marker is
    read at most that often)."""
    while not await asyncio.to_thread(maintenance.state.is_active):
        await asyncio.sleep(maintenance.CHECK_SECONDS)


async def _receive(websocket: WebSocket, registry: AgentRegistry, bind, source_id: int) -> None:
    try:
        while True:
            message = await websocket.receive_json()
            registry.touch(source_id, websocket)
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            if kind == "fetch_chunk":
                # Awaited before reading on, so the file is written as it
                # arrives and a slow disk slows the agent down.
                await registry.receive_chunk(source_id, message, websocket)
            elif kind == "archive_member":
                # The start of the next member of a fetch_archive,
                # in order with its chunks.
                await registry.receive_archive_member(source_id, message, websocket)
            elif kind in ("upgrade_progress", "upgrade_failed"):
                # An accepted upgrade's progress, from the current
                # connection only, written to its attempt off the loop.
                if registry.is_current(source_id, websocket):
                    await asyncio.to_thread(on_agent_message, bind, source_id, message)
            elif kind == "pong":
                pass  # the keepalive only needs to know something arrived
            elif kind == "progress":
                # A content command asked for progress is still running
                # (FEATURE_PROGRESS); never a command's answer.
                registry.receive_progress(source_id, message, websocket)
            else:
                registry.resolve_response(source_id, message, websocket)
    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:
        # The server closed this socket (a newer connection replaced it, or
        # registry.disconnect) while a message was on its way: the next read
        # finds it closed. Anything else is raised as before.
        if not _closed_by_server(exc):
            raise
        logger.debug("agent.receive_after_close", source_id=source_id)


_NOT_CONNECTED = 'WebSocket is not connected. Need to call "accept" first.'


def _closed_by_server(exc: RuntimeError) -> bool:
    """Whether a read failed only because the server had closed the socket:
    Starlette's WebSocketDisconnected, or the plain RuntimeError with the
    same message that older Starlette versions raise instead."""
    return isinstance(exc, WebSocketDisconnected) or str(exc) == _NOT_CONNECTED


@router.get("/agent/binaries/{name}")
def agent_binary(name: str, request: Request, session: Session = Depends(get_session)):
    """The agent binaries bundled with this server, for agents that
    upgrade from the portal on a host without internet access: the
    release's SHA256SUMS, its signature, and the binaries of this server's
    version, nothing else. Only with an enabled agent source's token. The
    agent checks the signature and the hash itself, so the files are
    served as they are."""
    authorized = _agent_source(session, _bearer(request.headers.get("authorization", "")))
    # The connection goes back to the pool before the file is sent: the
    # request's session is only closed once the response is over, and an
    # agent on a slow link would hold it for the whole transfer.
    end_transaction(session)
    if authorized is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authorized")
    path = binary_path(name)
    if path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)
