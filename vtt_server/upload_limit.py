"""Refuse oversize upload bodies before Starlette's multipart parser spools them to a temp file on disk."""

from collections.abc import Callable

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Room for the form fields and multipart framing around the file itself.
FORM_OVERHEAD = 1024 * 1024


def _declared_length(scope: Scope) -> int:
    declared = dict(scope["headers"]).get(b"content-length", b"")
    return int(declared) if declared.isdigit() else 0


class UploadSizeLimit:
    """ASGI middleware: ``POST`` to ``paths`` may carry at most ``limit()`` bytes of file (plus form overhead).

    A declared ``Content-Length`` over the limit is answered with 413 without reading the body. A body that is chunked,
    or that lies about its length, is cut off as soon as the bytes received pass the limit.
    """

    def __init__(self, app: ASGIApp, limit: Callable[[], int], paths: frozenset[str]) -> None:
        self.app = app
        self.limit = limit
        self.paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in self.paths:
            await self.app(scope, receive, send)
            return
        limit = self.limit()
        refusal = JSONResponse({"detail": f"File too large. Maximum size: {limit} bytes"}, status_code=413)
        ceiling = limit + FORM_OVERHEAD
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
