"""Refuse oversize request bodies (uploads and everything else) before they are parsed or spooled to disk."""

import json
import os
import re
from collections.abc import Callable
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Every other POST, PUT and PATCH body (JSON, forms) may carry at most this many bytes unless VTT_MAX_BODY_SIZE says otherwise.
DEFAULT_MAX_BODY = 1024 * 1024


def positive_int_env(name: str, default: int) -> int:
    """An integer from the environment; ``default`` when unset, not a number or not positive."""
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


def max_body_size() -> int:
    """The cap for non-upload bodies: ``VTT_MAX_BODY_SIZE`` bytes, or 1 MiB when unset, not a number or not positive."""
    return positive_int_env("VTT_MAX_BODY_SIZE", DEFAULT_MAX_BODY)


# Room for the form fields and multipart framing around the file itself.
FORM_OVERHEAD = 1024 * 1024


def _declared_length(scope: Scope) -> int:
    declared = dict(scope["headers"]).get(b"content-length", b"")
    return int(declared) if declared.isdigit() else 0


# How OpenAPI marks a file field: ``format: binary`` (3.0) or ``contentMediaType`` (3.1, what FastAPI emits now).
_FILE_MARKERS = ('"format": "binary"', '"contentMediaType"')


def _upload_patterns(openapi: dict[str, Any]) -> list[re.Pattern[str]]:
    """Path patterns of every ``POST`` operation whose multipart body carries a file (a file field)."""
    schemas = openapi.get("components", {}).get("schemas", {})
    patterns = []
    for path, item in openapi.get("paths", {}).items():
        multipart = item.get("post", {}).get("requestBody", {}).get("content", {}).get("multipart/form-data")
        if multipart is None:
            continue
        schema = schemas.get(multipart["schema"].get("$ref", "").rsplit("/", 1)[-1], multipart["schema"])
        if any(marker in json.dumps(schema) for marker in _FILE_MARKERS):
            patterns.append(re.compile("^" + re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(path)) + "$"))
    return patterns


class BodySizeLimit:
    """ASGI middleware that caps the body of every ``POST``, ``PUT`` and ``PATCH``.

    A ``POST`` to a file-upload route may carry at most ``limit()`` bytes of file (plus form overhead); any other body at
    most ``body_limit()`` bytes (``VTT_MAX_BODY_SIZE``, 1 MiB by default).

    The upload routes are read from the app's own OpenAPI schema (every ``POST`` with a multipart ``UploadFile`` /
    ``File`` parameter), so a new upload route is limited without anyone adding it to a list.

    A declared ``Content-Length`` over the limit is answered with 413 without reading the body. A body that is chunked,
    or that lies about its length, is cut off as soon as the bytes received pass the limit.
    """

    def __init__(self, app: ASGIApp, limit: Callable[[], int], body_limit: Callable[[], int] = max_body_size) -> None:
        self.app = app
        self.limit = limit
        self.body_limit = body_limit
        self._schema: dict[str, Any] | None = None
        self._patterns: list[re.Pattern[str]] = []

    def _is_upload(self, scope: Scope) -> bool:
        openapi = scope["app"].openapi()  # FastAPI caches it, so this is a lookup after the first request
        if openapi is not self._schema:
            self._schema, self._patterns = openapi, _upload_patterns(openapi)
        return any(pattern.match(scope["path"]) for pattern in self._patterns)

    def _ceiling_and_refusal(self, scope: Scope) -> tuple[int, JSONResponse]:
        if scope["method"] == "POST" and self._is_upload(scope):
            limit = self.limit()
            return limit + FORM_OVERHEAD, JSONResponse(
                {"detail": f"File too large. Maximum size: {limit} bytes"}, status_code=413
            )
        limit = self.body_limit()
        return limit, JSONResponse({"detail": f"Request body too large. Maximum size: {limit} bytes"}, status_code=413)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return
        ceiling, refusal = self._ceiling_and_refusal(scope)
        if _declared_length(scope) > ceiling:
            await refusal(scope, receive, send)
            return
        await _CutOff(self.app, ceiling, refusal).run(scope, receive, send)


class _CutOff:
    """One request's streaming guard: counts body bytes and swaps the app's answer for the 413 once past the ceiling."""

    def __init__(self, app: ASGIApp, ceiling: int, refusal: JSONResponse) -> None:
        self.app, self.ceiling, self.refusal = app, ceiling, refusal
        self.received = 0
        self.exceeded = False
        self.refused = False

    async def receive(self, receive: Receive) -> Message:
        if self.exceeded:
            return {"type": "http.disconnect"}
        message = await receive()
        if message["type"] == "http.request":
            self.received += len(message.get("body", b""))
            if self.received > self.ceiling:
                self.exceeded = True
                return {"type": "http.disconnect"}
        return message

    async def send(self, scope: Scope, receive: Receive, send: Send, message: Message) -> None:
        if not self.exceeded:
            await send(message)
        elif not self.refused:  # whatever the app answers to a cut-off body is replaced by the 413
            self.refused = True
            await self.refusal(scope, receive, send)

    async def run(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def guarded_receive() -> Message:
            return await self.receive(receive)

        async def guarded_send(message: Message) -> None:
            await self.send(scope, receive, send, message)

        await self.app(scope, guarded_receive, guarded_send)
        if self.exceeded and not self.refused:
            await self.refusal(scope, receive, send)
