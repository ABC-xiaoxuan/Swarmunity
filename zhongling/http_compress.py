"""Safe, SSE-friendly pure ASGI GZip middleware & compression helpers for Swarmunity.

Unlike Starlette's BaseHTTPMiddleware or default GZipMiddleware, this middleware:
- Strictly skips `text/event-stream` (SSE), `206 Partial Content` (Range), `HEAD`,
  and any response without a known bounded `Content-Length` (so streams are never buffered).
- Only compresses known compressible MIME types (JSON, JS, CSS, HTML, plain text, SVG, XML)
  above `min_size` and below `max_size`.
- Preserves existing headers and appends `Accept-Encoding` to `Vary`.
"""

from __future__ import annotations

import gzip
from typing import Any


COMPRESSIBLE_TYPES = frozenset(
    {
        "application/json",
        "application/javascript",
        "text/javascript",
        "application/x-javascript",
        "text/css",
        "text/html",
        "text/plain",
        "image/svg+xml",
        "application/xml",
        "text/xml",
    }
)


def is_compressible_content_type(content_type: str | None) -> bool:
    """Return True if the MIME type benefits from gzip and is NOT an SSE stream."""
    if not content_type:
        return False
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime or mime == "text/event-stream":
        return False
    if mime in COMPRESSIBLE_TYPES:
        return True
    if mime.startswith("text/") or mime.endswith("+json") or mime.endswith("+xml"):
        return True
    return False


def _accepts_gzip(headers: list[tuple[bytes, bytes]]) -> bool:
    for k, v in headers:
        if k.lower() == b"accept-encoding":
            val = v.decode("latin1", errors="ignore").lower()
            for part in val.split(","):
                token = part.strip()
                if not token:
                    continue
                enc, *params = [p.strip() for p in token.split(";")]
                if enc == "gzip":
                    # Respect explicit q=0 rejection
                    q_zero = False
                    for p in params:
                        if p.startswith("q="):
                            try:
                                if float(p[2:].strip()) <= 0.0:
                                    q_zero = True
                            except ValueError:
                                pass
                    if not q_zero:
                        return True
    return False


def _merge_vary_accept_encoding(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    out: list[tuple[bytes, bytes]] = []
    found_vary = False
    for k, v in headers:
        if k.lower() == b"vary":
            found_vary = True
            existing = v.decode("latin1", errors="ignore")
            parts = [p.strip() for p in existing.split(",") if p.strip()]
            if not any(p.lower() == "accept-encoding" for p in parts):
                parts.append("Accept-Encoding")
            out.append((k, ", ".join(parts).encode("latin1")))
        else:
            out.append((k, v))
    if not found_vary:
        out.append((b"vary", b"Accept-Encoding"))
    return out


class SafeGZipMiddleware:
    """Pure ASGI GZip middleware that never touches SSE or unbounded streaming responses."""

    def __init__(
        self,
        app: Any,
        *,
        min_size: int = 1024,
        max_size: int = 8 * 1024 * 1024,
        compresslevel: int = 5,
    ) -> None:
        self.app = app
        self.min_size = min_size
        self.max_size = max_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") == "HEAD":
            await self.app(scope, receive, send)
            return
        if not _accepts_gzip(scope.get("headers") or []):
            await self.app(scope, receive, send)
            return

        buffering = False
        start_msg: dict[str, Any] | None = None
        body_chunks: list[bytes] = []

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal buffering, start_msg

            mtype = message.get("type")
            if mtype == "http.response.start":
                status = int(message.get("status") or 200)
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers") or [])
                hdr_map = {k.lower(): v.decode("latin1", errors="ignore") for k, v in raw_headers}

                content_type = hdr_map.get(b"content-type", "")
                content_encoding = hdr_map.get(b"content-encoding", "")
                content_length_raw = hdr_map.get(b"content-length", "")

                can_compress = (
                    200 <= status < 300
                    and status not in (204, 206)
                    and not content_encoding
                    and is_compressible_content_type(content_type)
                )
                if can_compress and content_length_raw:
                    try:
                        clen = int(content_length_raw)
                        if clen < self.min_size or clen > self.max_size:
                            can_compress = False
                    except ValueError:
                        can_compress = False
                else:
                    # Unbounded StreamingResponse (no Content-Length) -> pass straight through!
                    can_compress = False

                if can_compress:
                    buffering = True
                    start_msg = {"type": "http.response.start", "status": status, "headers": raw_headers}
                    return

                await send(message)
                return

            if mtype == "http.response.body" and buffering:
                chunk = message.get("body") or b""
                if chunk:
                    body_chunks.append(chunk)
                if message.get("more_body", False):
                    return

                raw = b"".join(body_chunks)
                body_chunks.clear()
                assert start_msg is not None
                orig_headers: list[tuple[bytes, bytes]] = list(start_msg["headers"])

                gz = gzip.compress(raw, compresslevel=self.compresslevel) if len(raw) >= self.min_size else raw
                if len(gz) < len(raw):
                    new_headers = [
                        (k, v) for k, v in orig_headers if k.lower() != b"content-length"
                    ]
                    new_headers = _merge_vary_accept_encoding(new_headers)
                    new_headers.append((b"content-encoding", b"gzip"))
                    new_headers.append((b"content-length", str(len(gz)).encode("latin1")))
                    await send({"type": "http.response.start", "status": start_msg["status"], "headers": new_headers})
                    await send({"type": "http.response.body", "body": gz, "more_body": False})
                else:
                    await send(start_msg)
                    await send({"type": "http.response.body", "body": raw, "more_body": False})
                buffering = False
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)
