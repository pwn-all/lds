"""LAN capture: an opt-in, short-lived HTTPS listener that serves the capture page to a phone on the
local network and accepts its snapshot documents into an inbox.

It is not the API: a separate raw asyncio TLS server on one interface, a one-time token in the path, no cookies or
sessions (request cookies are never read), a strict CSP, the body size checked before reading, bodies never logged,
and it stops itself after its TTL or the maximum number of submissions."""

from __future__ import annotations

import asyncio
import base64
import builtins
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil
from pydantic import ValidationError

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.logging import redactor
from lds.core.paths import ensure_private_dir
from lds.devicelab.registry import changed
from lds.devicelab.schemas import MAX_DOC_BYTES, DeviceSnapshotDoc, LanCaptureStart, canonical_json
from lds.models.orm import new_id

CAPTURE_PAGE = Path(__file__).resolve().parents[1] / "web" / "dist" / "capture.html"
_ID = re.compile(r"^[0-9a-f-]{36}$")
ECHO_ORIGIN = re.compile(r"https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?")
SW_CSP = "default-src 'none'"  # the capture page's service worker reads its own scope only
# Unauthenticated LAN peers must not exhaust the control plane's descriptors: connections over the cap are closed
# before the TLS handshake, and a handshake that does not finish in time is dropped.
MAX_CONNECTIONS = 16
HANDSHAKE_TIMEOUT = 10.0
_REASONS = {
    200: "OK",
    201: "Created",
    400: "Bad Request",
    404: "Not Found",
    409: "Conflict",
    411: "Length Required",
    413: "Payload Too Large",
    415: "Unsupported Media Type",
}


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def csp_for(html: str, connect: str | None = None) -> str:
    """Only the page's own inline script and style run (by hash); it may talk only to this listener (and `connect`,
    the https origin of the network echo an lds-echo meta names); its workers are blob: ones and capture-sw.js."""
    if connect is not None and not ECHO_ORIGIN.fullmatch(connect):
        raise ValueError(f"not an https origin: {connect!r}")
    scripts = [s for s in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S | re.I) if s.strip()]
    styles = [s for s in re.findall(r"<style\b[^>]*>(.*?)</style>", html, re.S | re.I) if s.strip()]
    return "; ".join(
        [
            "default-src 'none'",
            "script-src " + (" ".join(map(_sha, scripts)) or "'none'"),
            "style-src " + (" ".join(map(_sha, styles)) or "'none'"),
            "img-src data:",
            "connect-src 'self'" + (f" {connect}" if connect else ""),
            "worker-src 'self' blob:",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",
        ]
    )


def host_addresses() -> set[str]:
    return {
        a.address
        for addrs in psutil.net_if_addrs().values()
        for a in addrs
        if a.family in (socket.AF_INET, socket.AF_INET6)
    }


def lan_addresses() -> builtins.list[str]:
    """Addresses the listener may bind: this host's private-network IPs (RFC 1918, IPv6 ULA), never a public,
    loopback or link-local one."""
    out = []
    for a in host_addresses():
        with contextlib.suppress(ValueError):
            ip = ipaddress.ip_address(a)
            if ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast):
                out.append(a)
    return sorted(out)


class LanCapture:
    def __init__(self, c: Any, page: Path = CAPTURE_PAGE) -> None:
        self.c = c
        self.page = page
        self.inbox = ensure_private_dir(c.settings.data_dir / "device-lab" / "inbox")
        self.server: asyncio.Server | None = None
        self.state: dict[str, Any] = {}
        self._token = ""
        self._html = b""
        self._sw: bytes | None = None
        self._csp = ""
        self._timer: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()  # two concurrent starts must not both bind
        self._ssl: ssl.SSLContext | None = None
        self._open = 0  # connections being served

    # ---- lifecycle -------------------------------------------------------------------------------------------
    async def start(self, body: LanCaptureStart, actor: str = "system") -> dict[str, Any]:
        async with self._lock:
            return await self._start(body, actor)

    async def _start(self, body: LanCaptureStart, actor: str) -> dict[str, Any]:
        if self.server is not None:
            raise Conflict("LAN capture is already running", hint="stop it first")
        if not self.page.is_file():
            raise LdsError(
                "web_ui_not_built", "the capture page is not built", status=409, hint="run `npm run build` in frontend/"
            )
        if body.bind not in lan_addresses():
            raise LdsError(
                "bad_bind",
                f"{body.bind} is not a LAN address of this host",
                status=422,
                details={"addresses": lan_addresses()},
            )
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes

        from lds.diagnostics.testlab import self_signed, server_ssl

        cert, key = await asyncio.to_thread(self_signed, "lds-capture", (body.bind,))
        self._html = self.page.read_bytes()
        sw = self.page.with_name("capture-sw.js")  # the page's service worker (browser.worker_scopes), built beside it
        self._sw = sw.read_bytes() if sw.is_file() else None
        self._csp = csp_for(self._html.decode())
        self._token = secrets.token_urlsafe(24)
        redactor.register(self._token)
        self._ssl = server_ssl(cert, key)
        self.server = await asyncio.start_server(self._handle, body.bind, 0)  # TLS per connection: see _handle
        port = self.server.sockets[0].getsockname()[1]
        host = f"[{body.bind}]" if ":" in body.bind else body.bind
        expires = datetime.now(UTC) + timedelta(minutes=body.ttl_minutes)
        self.state = {
            "url": f"https://{host}:{port}/c/{self._token}/",
            "bind": body.bind,
            "port": port,
            "expires_at": expires.isoformat(),
            "cert_sha256": x509.load_pem_x509_certificate(cert).fingerprint(hashes.SHA256()).hex(":").upper(),
            "submissions": 0,
            "max_submissions": body.max_submissions,
        }
        self._timer = asyncio.create_task(self._expire(body.ttl_minutes * 60))
        details = {"bind": body.bind, "port": port, "ttl_minutes": body.ttl_minutes}
        await changed(self.c, "lan_capture", "start", None, actor, details)
        return self.status()

    def status(self) -> dict[str, Any]:
        return {"active": self.server is not None, **self.state, "addresses": lan_addresses()}

    async def stop(self, reason: str = "stopped", actor: str = "system") -> None:
        if self.server is None:
            return
        self.server.close()  # stop listening; a connection in progress finishes its reply
        self.server, self._token = None, ""
        self.state = {**self.state, "stopped": reason}
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None
        await changed(self.c, "lan_capture", reason, None, actor)

    async def _expire(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        await self.stop("expired")

    # ---- HTTP ------------------------------------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._open >= MAX_CONNECTIONS or self._ssl is None:
            writer.close()
            return
        self._open += 1
        try:
            await writer.start_tls(self._ssl, ssl_handshake_timeout=HANDSHAKE_TIMEOUT)
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
            m = re.fullmatch(r"/c/([A-Za-z0-9_-]{1,64})/(submit|capture-sw\.js)?", urlsplit(target).path)
            token = self._token
            if not token or not m or not hmac.compare_digest(m[1], token):
                await self._reply(writer, 404, b"not found")
            elif method == "GET" and not m[2]:
                await self._reply(
                    writer, 200, self._html, "text/html; charset=utf-8", {"Content-Security-Policy": self._csp}
                )
            elif method == "GET" and m[2] == "capture-sw.js" and self._sw is not None:
                csp = {"Content-Security-Policy": SW_CSP}
                await self._reply(writer, 200, self._sw, "text/javascript; charset=utf-8", csp)
            elif method == "POST" and m[2] == "submit":
                await self._submit(reader, writer, headers)
            else:
                await self._reply(writer, 404, b"not found")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError, OSError):
            pass  # ssl.SSLError (a failed handshake) is an OSError
        finally:
            self._open -= 1
            writer.close()

    async def _submit(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, headers: dict[str, str]
    ) -> None:
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return await self._reply(writer, 415, b'{"error":"send application/json"}')
        if not headers.get("content-length", "").isdigit():
            return await self._reply(writer, 411, b'{"error":"Content-Length required"}')
        length = int(headers["content-length"])
        if length > MAX_DOC_BYTES:  # before reading anything
            return await self._reply(writer, 413, b'{"error":"the document is larger than 4 MiB"}')
        listener = self.server
        body = await asyncio.wait_for(reader.readexactly(length), 60)
        if listener is None or self.server is not listener:
            return await self._reply(writer, 404, b"not found")
        try:
            doc = DeviceSnapshotDoc.model_validate_json(body)
        except ValidationError as e:
            errors = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors(include_input=False)[:5]]
            return await self._reply(
                writer, 400, json.dumps({"error": "invalid snapshot document", "details": errors}).encode()
            )
        data = doc.model_dump(mode="json")
        if len(canonical_json(data)) > MAX_DOC_BYTES:
            return await self._reply(writer, 413, b'{"error":"the stored document would exceed 4 MiB"}')
        # stopped while this request was in flight, or the last slot is taken: the check and the reservation of a
        # slot run with no await between them, so concurrent requests cannot pass the cap
        if self.server is None or self.state["submissions"] >= self.state["max_submissions"]:
            return await self._reply(writer, 404, b"not found")
        self.state["submissions"] += 1
        item_id = new_id()
        peer = writer.get_extra_info("peername")
        record = {
            "id": item_id,
            "received_at": datetime.now(UTC).isoformat(),
            "remote": peer[0] if peer else None,
            "doc": data,
        }
        path = self.inbox / f"{item_id}.json"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            self.state["submissions"] -= 1
            return await self._reply(writer, 409, b'{"error":"inbox item already exists"}')
        except OSError:
            self.state["submissions"] -= 1
            raise
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f)
        except BaseException:
            path.unlink(missing_ok=True)
            self.state["submissions"] -= 1  # nothing was stored: the slot is free again
            raise
        await changed(self.c, "inbox", "received", item_id, "lan", {"remote": record["remote"]})
        if self.server is listener and self.state["submissions"] >= self.state["max_submissions"]:
            await self.stop("max_submissions")  # this request still gets its reply
        await self._reply(writer, 201, json.dumps({"id": item_id}).encode())
        return None

    @staticmethod
    async def _reply(
        writer: asyncio.StreamWriter,
        code: int,
        body: bytes,
        ctype: str = "application/json",
        extra: dict[str, str] | None = None,
    ) -> None:
        head = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Connection": "close",
            **(extra or {}),
        }
        writer.write(
            f"HTTP/1.1 {code} {_REASONS[code]}\r\n".encode()
            + "".join(f"{k}: {v}\r\n" for k, v in head.items()).encode()
            + b"\r\n"
            + body
        )
        await writer.drain()

    # ---- inbox -----------------------------------------------------------------------------------------------
    def _path(self, item_id: str) -> Path:
        p = self.inbox / f"{item_id}.json"
        if not _ID.fullmatch(item_id) or p.is_symlink() or not p.is_file():
            raise NotFound("inbox item", item_id)
        return p

    @staticmethod
    def _record(path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_bytes())
            if (
                isinstance(data, dict)
                and data.get("id") == path.stem
                and isinstance(data.get("doc"), dict)
                and isinstance(data.get("received_at"), str)
            ):
                return data
        except FileNotFoundError:
            raise NotFound("inbox item", path.stem) from None
        except (ValueError, RecursionError):
            pass
        raise LdsError("bad_inbox_item", "invalid inbox record", status=422)

    def inbox_list(self) -> builtins.list[dict[str, Any]]:
        out = []
        for p in sorted(self.inbox.glob("*.json"), key=lambda p: p.lstat().st_mtime, reverse=True):
            if not _ID.fullmatch(p.stem) or p.is_symlink() or not p.is_file():
                continue
            with contextlib.suppress(LdsError, OSError):
                r = self._record(p)
                doc = r["doc"]
                out.append(
                    {
                        "id": r["id"],
                        "received_at": r["received_at"],
                        "remote": r.get("remote"),
                        "device": doc.get("device"),
                        "captured_at": doc.get("captured_at"),
                        "size": p.stat().st_size,
                    }
                )
        return out

    def inbox_get(self, item_id: str) -> dict[str, Any]:
        return self._record(self._path(item_id))

    def inbox_delete(self, item_id: str) -> None:
        self._path(item_id).unlink()

    @contextlib.contextmanager
    def inbox_take(self, item_id: str) -> Iterator[dict[str, Any]]:
        """The item, taken out of the inbox for the caller (an atomic rename, so a concurrent save or delete of it
        finds nothing): gone when the caller succeeds, back in the inbox when it fails."""
        p = self._path(item_id)
        taken = p.with_suffix(".taken")
        try:
            p.rename(taken)
        except FileNotFoundError:
            raise NotFound("inbox item", item_id) from None
        try:
            yield self._record(taken)
        except BaseException:
            taken.rename(p)
            raise
        taken.unlink()
