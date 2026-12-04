"""WebSocket passthrough for the MITM proxy.

Once TLS is terminated, a browser's WebSocket request arrives as an HTTP Upgrade. We complete the handshake with the
browser, open the matching WebSocket upstream through curl_cffi (so it carries the Safari TLS fingerprint and, through
the proxy's upstream, the exit IP), and relay frames both ways. Minimal RFC 6455 codec: text/binary/close/ping/pong,
reassembling client fragments into whole messages; server frames are relayed one recv at a time.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import struct
import threading
from typing import Any

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_TEXT, _OP_BINARY, _OP_CLOSE, _OP_PING, _OP_PONG = 0x1, 0x2, 0x8, 0x9, 0xA


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _GUID).encode(), usedforsecurity=False).digest()).decode()


def _read_exact(fp: Any, n: int) -> bytes:
    buf = fp.read(n)
    return buf if buf and len(buf) == n else b""


def read_message(fp: Any) -> tuple[int, bytes] | None:
    """Read one WebSocket message from the client (reassembling fragments). Returns (opcode, payload) or None at EOF."""
    first_opcode: int | None = None
    payload = bytearray()
    while True:
        header = _read_exact(fp, 2)
        if len(header) < 2:
            return None
        fin = header[0] & 0x80
        opcode = header[0] & 0x0F
        masked = header[1] & 0x80
        length = header[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", _read_exact(fp, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", _read_exact(fp, 8))[0]
        mask = _read_exact(fp, 4) if masked else b"\x00\x00\x00\x00"
        data = bytearray(_read_exact(fp, length))
        for i in range(length):
            data[i] ^= mask[i & 3]
        if opcode in (_OP_CLOSE, _OP_PING, _OP_PONG):  # control frames are never fragmented
            return opcode, bytes(data)
        if opcode != 0x0:
            first_opcode = opcode
        payload += data
        if fin:
            return (first_opcode or _OP_BINARY), bytes(payload)


def write_message(sock: Any, opcode: int, payload: bytes) -> None:
    """Send one unfragmented, unmasked server frame to the client."""
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    sock.sendall(bytes(header) + payload)


def relay(sock: Any, fp: Any, ws: Any, flags: Any) -> None:
    """Relay frames between the client socket and the upstream curl_cffi WebSocket until either side closes, then
    close the upstream. `ws` is opened with autoclose=False: its recv() would free the curl handle on a close while
    the pump may be sending, and curl handles are not thread-safe."""
    op_to_flag = {_OP_TEXT: flags.TEXT, _OP_BINARY: flags.BINARY, _OP_PING: flags.PING, _OP_PONG: flags.PONG}
    stop = threading.Event()
    lock = threading.Lock()  # the pump's sends and the final close never overlap
    passed_on = threading.Event()  # the page's close went upstream

    def client_to_upstream() -> None:
        with contextlib.suppress(Exception):  # a closed/broken side just ends the relay
            while not stop.is_set():
                msg = read_message(fp)
                if msg is None or msg[0] == _OP_CLOSE:
                    with lock:  # the page's close (an empty one at EOF): upstream answers with its own, recv() ends
                        ws.send(msg[1] if msg else b"", flags.CLOSE)
                    passed_on.set()
                    break
                with lock:
                    ws.send(msg[1], op_to_flag.get(msg[0], flags.BINARY))
        stop.set()

    pump = threading.Thread(target=client_to_upstream, name="lds-ws-c2u", daemon=True)
    pump.start()
    with contextlib.suppress(Exception):
        while not stop.is_set():
            data, flag = ws.recv()
            if flag & flags.CLOSE:
                break
            opcode = _OP_TEXT if flag & flags.TEXT else (_OP_PONG if flag & flags.PONG else _OP_BINARY)
            write_message(sock, opcode, data)
    stop.set()
    with contextlib.suppress(Exception):
        write_message(sock, _OP_CLOSE, b"")
    with lock, contextlib.suppress(Exception):
        if passed_on.is_set():
            ws.terminate()  # the close handshake is done: no second close frame
        else:  # answer the upstream's close with its code, as autoclose did, or tell it the relay ended
            code = ws.close_code
            ws.close(1000 if code in (None, 1005) else code)
