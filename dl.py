# SPDX-FileCopyrightText: 2026 Fulcrum Technology Services
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Download listener for stories and the campaign book (v12, Morgan 2026-12-17).

Its own small ASGI app on its own port (FACET_DL_PORT, default 8814) - never the MCP port. One route:
GET /dl/<token>. The token (db._sign_download) is HMAC-signed and carries the player, what to serve, and an expiry;
the player's DB is chosen from the TOKEN, never from a header, so a link can only ever serve the story it was made
for. Everything else is 404. Publish it with any reverse proxy (route /dl/* to this port) and set FACET_PUBLIC_URL.
"""
import re
import time
from collections import defaultdict, deque

import db

RATE_LIMIT = 30          # requests per client per window
RATE_WINDOW = 60.0       # seconds
_HITS: "defaultdict[str, deque]" = defaultdict(deque)
_PATH = re.compile(r"^/dl/([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)$")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").casefold()).strip("-")[:80] or "story"


def _limited(client: str) -> bool:
    now = time.monotonic()
    q = _HITS[client]
    while q and now - q[0] > RATE_WINDOW:
        q.popleft()
    q.append(now)
    return len(q) > RATE_LIMIT


def _render(payload: dict):
    """-> (filename, markdown) or None. Runs with the token's player as the current user."""
    got = db._render_export(payload)
    return (got[1], got[2]) if got else None


async def _send(send, status: int, body: bytes, headers=None):
    base = [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer")]
    if not headers:
        base.append((b"content-type", b"text/plain; charset=utf-8"))
    await send({"type": "http.response.start", "status": status,
                "headers": base + (headers or []) + [(b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return
    client = (scope.get("client") or ("?", 0))[0]
    if _limited(client):
        await _send(send, 429, b"Too many requests\n")
        return
    m = _PATH.match(scope.get("path", ""))
    if not m or scope.get("method") not in ("GET", "HEAD"):
        await _send(send, 404, b"Not found\n")
        return
    payload = db._verify_download(m.group(1))
    if not payload:
        await _send(send, 404, b"Not found (the link may have expired - ask the GM for a new one)\n")
        return
    tok = db.set_current_user_id(payload.get("u") or None)
    try:
        out = _render(payload)
    finally:
        db.reset_current_user_id(tok)
    if not out:
        await _send(send, 404, b"Not found\n")
        return
    filename, md = out
    body = md.encode("utf-8")
    await _send(send, 200, b"" if scope["method"] == "HEAD" else body, [
        (b"content-type", b"text/markdown; charset=utf-8"),
        (b"content-disposition", f'attachment; filename="{filename}"'.encode())])
