"""Request dependencies: container access, session authentication, CSRF defence, rate limits.

* Sessions travel in an HttpOnly, SameSite=Strict cookie (Secure outside development).
* Every state-changing request must carry ``X-LexGraph-CSRF: 1``. Browsers cannot add a
  custom header cross-site without a CORS preflight, and the API grants no CORS.
* Rate limiting is an in-process token bucket per key. It protects a single API process;
  a multi-instance deployment needs a shared limiter (documented in DEPLOYMENT.md).
"""

import time
from collections import OrderedDict
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from lexgraph.common.errors import AuthenticationError
from lexgraph.security.model import Actor
from lexgraph_api.container import Container

SESSION_COOKIE = "lexgraph_session"
CSRF_HEADER = "X-LexGraph-CSRF"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def container(request: Request) -> Container:
    built: Container = request.app.state.container
    return built


ContainerDep = Annotated[Container, Depends(container)]


def session_token(request: Request) -> str:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")
    return token


async def current_actor(
    request: Request, services: ContainerDep, token: Annotated[str, Depends(session_token)]
) -> Actor:
    if request.method not in _SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing CSRF header")
    try:
        actor = await services.security.resolve_session(token)
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
    request.state.actor = actor  # lets a refused request be audited against its actor
    return actor


ActorDep = Annotated[Actor, Depends(current_actor)]


class RateLimiter:
    """Token bucket per key; ``capacity`` requests, refilled at ``per_second``."""

    def __init__(self, capacity: int, per_second: float, max_keys: int = 10_000) -> None:
        self._capacity = capacity
        self._rate = per_second
        self._max_keys = max_keys
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def allow(self, key: str, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        tokens, last = self._buckets.pop(key, (float(self._capacity), moment))
        tokens = min(self._capacity, tokens + (moment - last) * self._rate)
        allowed = tokens >= 1.0
        self._buckets[key] = (tokens - 1.0 if allowed else tokens, moment)
        while len(self._buckets) > self._max_keys:
            self._buckets.popitem(last=False)
        return allowed


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"
