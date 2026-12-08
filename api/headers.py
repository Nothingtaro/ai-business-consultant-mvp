"""Response headers that tell the browser how to treat the workspace.

Added to every response that does not set its own:

- `X-Content-Type-Options: nosniff`: a file is never run as a type it was not
  served as.
- `X-Frame-Options: DENY` (and `frame-ancestors 'none'` in the page's CSP):
  no other site can frame the workspace to trick a click.
- `Referrer-Policy: no-referrer`: a run's URL is not sent to the sites its
  sources link to.
- `Cache-Control: no-store` on `/api/`: every answer there depends on the
  visitor's cookie, so no shared cache may keep one.
- `Strict-Transport-Security` when the request came over HTTPS: the browser
  keeps to HTTPS, so a visitor's API key never travels in clear. Behind a
  proxy that ends TLS, the scheme is HTTPS only when uvicorn trusts the
  proxy's `X-Forwarded-Proto` (FORWARDED_ALLOW_IPS, docs/deployment.md).

The page itself gets `PAGE_CSP` from the route that serves it (api/main.py).
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The built workspace loads its script, styles and fonts from /assets, its
# icon from a data: URI, and talks to the API with fetch and EventSource.
# Nothing inline: React sets style props through the DOM, which CSP allows.
PAGE_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)

_ALWAYS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
)
_HSTS = (b"strict-transport-security", b"max-age=31536000")
_NO_STORE = (b"cache-control", b"no-store")


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = list(_ALWAYS)
        if scope.get("scheme") == "https":
            extra.append(_HSTS)
        if scope["path"].startswith("/api/"):
            extra.append(_NO_STORE)

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                headers.extend((name, value) for name, value in extra if name not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, with_headers)
