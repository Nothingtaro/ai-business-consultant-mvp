"""Guards that keep one client from using up the server: request body size,
per-IP request rates, and how many documents render at once.

The API is public and anonymous. The dollar caps in `api/main.py` bound what
runs can spend on the server's key; these bound what any request costs the
server itself (memory, disk, threads, CPU), whoever's key it carries.

State is in memory and per process, like the API's other live state (one
process with one worker is the supported shape). A restart resets the
counters; the daily dollar caps, kept in SQLite, still hold.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from fastapi import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def number_from_env(name: str, default: float) -> float:
    """A non-negative number from the environment; unset, unreadable or
    negative keeps `default`."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


# --- Request body size -------------------------------------------------------------


class BodyTooLarge(HTTPException):
    def __init__(self, message: str) -> None:
        super().__init__(413, message)


class BodySizeLimit:
    """Refuse a request body over its route's limit while it arrives.

    A check inside a route comes too late: Starlette spools an uploaded file
    to a temporary file before the route runs, with no size limit of its own
    (its `max_part_size` covers text fields only), and reads a JSON body
    whole into memory. So the bytes are counted as the server receives them.
    A declared Content-Length over the limit is refused before anything is
    read; a body sent without one (chunked) is cut off at the limit.

    `limit_for(path)` gives the limit in bytes and the message for a path; it
    is called per request, so a test can change the limits.
    """

    def __init__(self, app: ASGIApp, limit_for: Callable[[str], tuple[int, str]]) -> None:
        self.app = app
        self.limit_for = limit_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit, message = self.limit_for(scope["path"])
        declared = _content_length(scope)
        if declared is not None and declared > limit:
            await _refuse(send, message)
            return

        received = 0
        started = False

        async def counted() -> Message:
            nonlocal received
            event = await receive()
            if event["type"] == "http.request":
                received += len(event.get("body", b""))
                if received > limit:
                    # An HTTPException: FastAPI re-raises it from body parsing
                    # and answers 413, instead of a 400 "error parsing the body".
                    raise BodyTooLarge(message)
            return event

        async def tracked(event: Message) -> None:
            nonlocal started
            if event["type"] == "http.response.start":
                started = True
            await send(event)

        try:
            await self.app(scope, counted, tracked)
        except BodyTooLarge:
            # Reached only when nothing inside turned it into a response.
            if started:
                raise
            await _refuse(send, message)


def _content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


async def _refuse(send: Send, message: str) -> None:
    body = json.dumps({"detail": message}).encode()
    await send({
        "type": "http.response.start", "status": 413,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                    (b"connection", b"close")],
    })
    await send({"type": "http.response.body", "body": body})


# --- Requests per client IP --------------------------------------------------------

# Past this many tracked addresses, addresses idle for a whole window are
# dropped, so a stream of new addresses cannot grow the table without bound.
MAX_TRACKED_IPS = 10_000

_limits_lock = threading.Lock()


class IpLimit:
    """At most N requests per client IP in a rolling window. N comes from the
    environment variable `env` at each request (0 turns the limit off)."""

    def __init__(self, env: str, default: int, message: str, window_seconds: float = 3600.0) -> None:
        self.env = env
        self.default = default
        self.message = message
        self.window = window_seconds
        self.hits: dict[str, deque[float]] = {}

    def allowed(self) -> int:
        return int(number_from_env(self.env, self.default))

    def _recent(self, ip: str, now: float) -> deque[float]:
        if len(self.hits) > MAX_TRACKED_IPS:
            for idle in [key for key, hits in self.hits.items() if not hits or now - hits[-1] > self.window]:
                del self.hits[idle]
        recent = self.hits.setdefault(ip, deque())
        while recent and now - recent[0] > self.window:
            recent.popleft()
        return recent


def take(ip: str, *limits: IpLimit) -> None:
    """Count one request from `ip` against every limit, or against none: a
    request one limit refuses does not use up the others' allowance."""
    now = time.monotonic()
    with _limits_lock:
        active = [(limit, limit.allowed()) for limit in limits]
        active = [(limit, n) for limit, n in active if n > 0]
        for limit, n in active:
            recent = limit._recent(ip, now)
            if len(recent) >= n:
                retry = max(1, int(limit.window - (now - recent[0])) + 1)
                raise HTTPException(429, limit.message, headers={"Retry-After": str(retry)})
        for limit, _ in active:
            limit._recent(ip, now).append(now)


# Runs on the server's key. The daily dollar caps are per visitor cookie, and
# a new cookie is one cleared cookie away; this follows the client IP, so one
# client cannot spend the whole day's server allowance for everyone.
SERVER_KEY_RUNS = IpLimit(
    "MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR", 30,
    "Too many runs on the demo key from this network in the last hour. "
    "Add your own API key in Settings, or try again later.",
)
# Every new or resumed run, whoever's key it uses. A visitor's own key is
# their money, but each run still holds a thread and a stored record here,
# and a made-up key still creates a (failed) run.
RUNS = IpLimit(
    "MAX_RUNS_PER_IP_PER_HOUR", 60,
    "Too many runs from this network in the last hour. Try again later.",
)
UPLOADS = IpLimit(
    "MAX_UPLOADS_PER_IP_PER_HOUR", 30,
    "Too many uploads from this network in the last hour. Try again later.",
)
EXPORTS = IpLimit(
    "MAX_EXPORTS_PER_IP_PER_HOUR", 60,
    "Too many downloads from this network in the last hour. Try again later.",
)
ALL_LIMITS = (SERVER_KEY_RUNS, RUNS, UPLOADS, EXPORTS)


def reset() -> None:
    """Forget every count (tests)."""
    with _limits_lock:
        for limit in ALL_LIMITS:
            limit.hits.clear()


# --- Document rendering ------------------------------------------------------------

# A deck PDF takes about two seconds of CPU and the memo under one. Renders
# beyond these slots wait briefly, then get a 503: waiting longer would hold
# the request threads every other endpoint needs.
RENDER_SLOTS = 2
RENDER_WAIT_SECONDS = 10.0
_render_slots = threading.BoundedSemaphore(RENDER_SLOTS)


@contextmanager
def render_slot() -> Iterator[None]:
    if not _render_slots.acquire(timeout=RENDER_WAIT_SECONDS):
        raise HTTPException(503, "The server is busy building other documents. Try again in a moment.",
                            headers={"Retry-After": "10"})
    try:
        yield
    finally:
        _render_slots.release()
