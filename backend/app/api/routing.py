"""The route class of every API router: a synchronous endpoint ends, in
the thread it runs in, the read transaction of each session among its
arguments (a Session, or the session of a model it was given) before it
returns, so the request holds no database connection while it waits for
the thread that validates and sends its answer (app/db.py,
`ends_read_transaction`). Generator, async and WebSocket endpoints are left
as they are."""

import inspect
from collections.abc import Callable
from typing import Any

from fastapi.routing import APIRoute

from app.db import ends_read_transaction


def _is_plain_sync(call: Callable[..., Any]) -> bool:
    target = inspect.unwrap(call)
    return not (
        inspect.iscoroutinefunction(target)
        or inspect.isgeneratorfunction(target)
        or inspect.isasyncgenfunction(target)
    )


class ReleasingRoute(APIRoute):
    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        if inspect.isfunction(inspect.unwrap(endpoint)) and _is_plain_sync(endpoint):
            endpoint = ends_read_transaction(endpoint)
        super().__init__(path, endpoint, **kwargs)
