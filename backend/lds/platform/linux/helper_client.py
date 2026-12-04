"""Client of lds-helper (JSON line over a unix socket; `netns.connect` returns a socket via SCM_RIGHTS)."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError


class HelperClient:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.exists()

    def _call(self, method: str, params: dict[str, Any], timeout: float) -> tuple[Any, int | None]:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(str(self.path))
        except OSError as e:
            s.close()
            raise LdsError(
                "helper_unavailable",
                f"lds-helper is not reachable at {self.path}: {e}",
                status=503,
                hint="start lds-helper as root (see INSTALL.md) to use OS isolation and virtual cameras",
            ) from e
        try:
            s.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
            buf, fd = b"", None
            while not buf.endswith(b"\n"):
                data, fds, _flags, _addr = socket.recv_fds(s, 1 << 20, 1)
                if fds:
                    fd = fds[0]
                if not data:
                    break
                buf += data
        except OSError as e:
            raise LdsError("helper_error", f"lds-helper {method}: {e}", status=502) from e
        finally:
            s.close()
        if not buf:
            raise LdsError("helper_error", f"lds-helper closed the connection during {method}", status=502)
        resp = json.loads(buf)
        if "error" in resp:
            if fd is not None:
                socket.close(fd)
            err = resp["error"]
            raise LdsError(
                err.get("code", "helper_error"),
                err.get("message", ""),
                status=err.get("status", 502),
                hint=err.get("hint"),
            )
        return resp["result"], fd

    async def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 90) -> Any:
        result, fd = await asyncio.to_thread(self._call, method, params or {}, timeout)
        if fd is not None:
            socket.close(fd)
        return result

    async def connect(self, profile_id: str, host: str, port: int, *, udp: bool = False) -> socket.socket:
        """A socket opened in the root namespace: TCP to a proxy endpoint, or UDP to a SOCKS5 relay."""
        _res, fd = await asyncio.to_thread(
            self._call,
            "netns.udp" if udp else "netns.connect",
            {"profile_id": profile_id, "host": host, "port": port},
            30,
        )
        if fd is None:
            raise LdsError("helper_error", "lds-helper returned no socket")
        sock = socket.socket(fileno=fd)
        sock.setblocking(False)
        return sock
