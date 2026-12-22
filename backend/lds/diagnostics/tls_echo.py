"""TLS/HTTP2 fingerprint echo: answers an HTTPS request with the JA3/JA4 of the client's ClientHello and the Akamai
fingerprint of its HTTP/2 connection, in the shape of tls.peet.ws /api/all (TrackMe) that the Device Lab WebKit
session reads (lds.devicelab.tls). Started by the testlab (`lds testlab`) and the tests: an offline endpoint.

JA3: md5 of "version,ciphers,extensions,groups,point_formats" (decimal, GREASE left out). JA4 (FoxIO): t + TLS
version + d/i (SNI) + cipher and extension counts + first/last character of the first ALPN, then the truncated sha256
of the sorted ciphers and of the sorted extensions (without SNI and ALPN) with the signature algorithms. Akamai:
"SETTINGS|WINDOW_UPDATE|PRIORITY|pseudo-header order" of the client's first frames.

As the network echo of the Device Lab capture page (`python -m lds.diagnostics.tls_echo`, or this file alone with
`hpack` installed): a certificate from files (re-read when renewed), CORS for the capture page's origin, every request
header in the order sent (HTTP/1.1 lines; HTTP/2 through HPACK), the SYN of the connection (a raw IPv4 socket:
CAP_NET_RAW) and the ClientHello of a QUIC Initial the browser sends after the Alt-Svc answer (UDP on the same
port). Client addresses are only keys for matching a connection with its SYN and its QUIC Initial: no answer holds one.

Two identical copies: backend/lds/diagnostics/tls_echo.py (LDS imports it) and capture/server/tls_echo.py (the
lds-capture server beside it, also published on its own); tests/unit/test_capture_app.py keeps them equal: edit both.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import socket
import socketserver
import ssl
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_TLS_VERSIONS = {0x0304: "13", 0x0303: "12", 0x0302: "11", 0x0301: "10", 0x0300: "s3"}
_PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
# HPACK static table entries of the pseudo-headers (RFC 7541 appendix A) -> Akamai's letters
_PSEUDO = {1: "a", 2: "m", 3: "m", 4: "p", 5: "p", 6: "s", 7: "s"}


def _grease(v: int) -> bool:
    return v & 0x0F0F == 0x0A0A and v >> 8 == v & 0xFF


def _u16s(b: bytes) -> list[int]:
    return [v for (v,) in struct.iter_unpack(">H", b[: len(b) // 2 * 2])]


def _quic_value(pid: int, value: bytes) -> Any:
    """A QUIC transport parameter's value: a number, version_information's versions, else its length (a connection
    ID is random, an unknown parameter may be anything)."""
    if pid == 0x11:  # version_information (RFC 9368): the chosen version, then the available ones
        versions = [v for (v,) in struct.iter_unpack(">I", value[: len(value) // 4 * 4])]
        return ["GREASE" if v & 0x0F0F0F0F == 0x0A0A0A0A else f"{v:08x}" for v in versions]
    if value and pid != 0x0F and pid % 31 != 27 and len(value) == 1 << (value[0] >> 6):
        return _varint(value, 0)[0]
    return {"length": len(value)}


def parse_client_hello(record: bytes) -> dict[str, Any]:
    """The JA3/JA4 fields of a TLS ClientHello record (one record: the 5-byte header and the handshake), and the
    sizes and lists those leave out."""
    p = 5 + 4  # record header, handshake type + length
    version = struct.unpack_from(">H", record, p)[0]
    p += 2 + 32
    session_id = record[p]
    p += 1 + record[p]  # session id
    n = struct.unpack_from(">H", record, p)[0]
    ciphers = _u16s(record[p + 2 : p + 2 + n])
    p += 2 + n
    compression = list(record[p + 1 : p + 1 + record[p]])
    p += 1 + record[p]  # compression methods
    end = p + 2 + struct.unpack_from(">H", record, p)[0] if p < len(record) else p
    p += 2
    out: dict[str, Any] = {"version": version, "ciphers": ciphers, "extensions": [], "groups": [], "formats": [],
                           "sigalgs": [], "alpn": [], "versions": [], "quic_parameters": [], "key_shares": [],
                           "cert_compression": [], "record_version": struct.unpack_from(">H", record, 1)[0],
                           "length": len(record) - 5, "session_id_length": session_id, "compression": compression,
                           "padding": None, "psk_modes": [], "alps": [], "record_size_limit": None,
                           "delegated_credentials": [], "extension_lengths": [], "quic_values": []}  # fmt: skip
    while p + 4 <= end:
        typ, size = struct.unpack_from(">HH", record, p)
        data = record[p + 4 : p + 4 + size]
        p += 4 + size
        out["extensions"].append(typ)
        out["extension_lengths"].append(size)
        if typ == 0x000A:
            out["groups"] = _u16s(data[2:])
        elif typ == 0x000B:
            out["formats"] = list(data[1:])
        elif typ == 0x000D:
            out["sigalgs"] = _u16s(data[2:])
        elif typ == 0x002B:
            out["versions"] = _u16s(data[1:])
        elif typ == 0x0039:  # QUIC transport parameters: their IDs in order (GREASE IDs are 31*N+27)
            q = 0
            while q < len(data):
                pid, q = _varint(data, q)
                size, q = _varint(data, q)
                name = pid if pid % 31 != 27 else "GREASE"
                out["quic_parameters"].append(name)
                out["quic_values"].append([name, _quic_value(pid, data[q : q + size])])
                q += size
        elif typ == 0x0010:
            q = 2
            while q < len(data):
                out["alpn"].append(data[q + 1 : q + 1 + data[q]])
                q += 1 + data[q]
        elif typ == 0x0033:  # key_share: the groups of the shares sent (the client may share fewer than it supports)
            q = 2
            while q + 4 <= len(data):
                group, size = struct.unpack_from(">HH", data, q)
                out["key_shares"].append(group)
                q += 4 + size
        elif typ == 0x001B:
            out["cert_compression"] = _u16s(data[1:])
        elif typ == 0x0015:
            out["padding"] = size
        elif typ == 0x002D:
            out["psk_modes"] = list(data[1:])
        elif typ in (0x4469, 0x44CD):  # ALPS (application settings), its earlier and its current number
            q = 2
            while q < len(data):
                out["alps"].append(data[q + 1 : q + 1 + data[q]].decode("latin-1"))
                q += 1 + data[q]
        elif typ == 0x001C and size == 2:
            out["record_size_limit"] = struct.unpack(">H", data)[0]
        elif typ == 0x0022:
            out["delegated_credentials"] = _u16s(data[2:])
    return out


def hello_fields(h: dict[str, Any]) -> dict[str, Any]:
    """A ClientHello's fields as JSON, in the order sent, GREASE values kept (0x?A?A), as TLS echoes list them."""
    keep = ("version", "ciphers", "extensions", "groups", "key_shares", "sigalgs", "versions", "formats",
            "cert_compression", "quic_parameters", "record_version", "length", "session_id_length", "compression",
            "padding", "psk_modes", "alps", "record_size_limit", "delegated_credentials",
            "extension_lengths")  # fmt: skip
    return {
        **{k: h[k] for k in keep},
        "alpn": [a.decode("latin-1") for a in h["alpn"]],
        "ech": 0xFE0D in h["extensions"],
    }


def ja3(h: dict[str, Any]) -> str:
    def dec(vs: list[int]) -> str:
        return "-".join(str(v) for v in vs if not _grease(v))

    return f"{h['version']},{dec(h['ciphers'])},{dec(h['extensions'])},{dec(h['groups'])},{dec(h['formats'])}"


def _sha12(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:12] if s else "000000000000"


def ja4(h: dict[str, Any], transport: str = "t") -> str:
    """`transport`: "t" (TCP), "q" (QUIC)."""
    ciphers = [c for c in h["ciphers"] if not _grease(c)]
    exts = [e for e in h["extensions"] if not _grease(e)]
    versions = [v for v in h["versions"] if not _grease(v)]
    ver = _TLS_VERSIONS.get(max(versions) if versions else h["version"], "00")
    alpn = "00"
    if h["alpn"] and h["alpn"][0]:
        first = h["alpn"][0]
        a, z = chr(first[0]), chr(first[-1])
        alpn = a + z if (a + z).isascii() and (a + z).isalnum() else first.hex()[0] + first.hex()[-1]
    head = f"{transport}{ver}{'d' if 0 in exts else 'i'}{min(len(ciphers), 99):02d}{min(len(exts), 99):02d}{alpn}"
    sig = ",".join(f"{s:04x}" for s in h["sigalgs"] if not _grease(s))
    rest = ",".join(sorted(f"{e:04x}" for e in exts if e not in (0x0000, 0x0010)))
    cipher_hash = _sha12(",".join(sorted(f"{c:04x}" for c in ciphers)))
    return f"{head}_{cipher_hash}_{_sha12(rest + (f'_{sig}' if sig else ''))}"


def ja4_r(h: dict[str, Any], transport: str = "t") -> str:
    """JA4_r: JA4 before hashing (the sorted ciphers, the sorted extensions without SNI and ALPN, the signatures)."""
    head = ja4(h, transport).split("_")[0]
    ciphers = ",".join(sorted(f"{c:04x}" for c in h["ciphers"] if not _grease(c)))
    exts = ",".join(sorted(f"{e:04x}" for e in h["extensions"] if not _grease(e) and e not in (0x0000, 0x0010)))
    sig = ",".join(f"{s:04x}" for s in h["sigalgs"] if not _grease(s))
    return f"{head}_{ciphers}_{exts}" + (f"_{sig}" if sig else "")


_QUIC_V1_SALT = bytes.fromhex("38762cf7f55934b34d179ae6a4c80cadccbb7f0a")


def _varint(b: bytes, p: int) -> tuple[int, int]:
    n = 1 << (b[p] >> 6)
    v = b[p] & 0x3F
    for i in range(1, n):
        v = (v << 8) | b[p + i]
    return v, p + n


def _expand_label(secret: bytes, label: str, length: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

    full = b"tls13 " + label.encode()
    info = struct.pack(">H", length) + bytes([len(full)]) + full + b"\0"
    return HKDFExpand(hashes.SHA256(), length, info).derive(secret)


def quic_initial(datagram: bytes) -> tuple[bytes, dict[int, bytes]] | None:
    """The client's QUIC v1 Initial packet in `datagram` (RFC 9001 §5: keys from its destination connection ID):
    (that ID, {offset: CRYPTO frame data}); None for any other packet. Only the first packet of the datagram is read."""
    import hmac

    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        if len(datagram) < 1200 or datagram[0] & 0xF0 != 0xC0 or datagram[1:5] != b"\0\0\0\1":
            return None  # not a long-header v1 Initial (type 0), or not padded to 1200 as a client's must be
        p = 5
        dcid = datagram[p + 1 : p + 1 + datagram[p]]
        p += 1 + datagram[p]
        p += 1 + datagram[p]  # source connection ID
        token, p = _varint(datagram, p)
        p += token
        length, p = _varint(datagram, p)
        secret = _expand_label(hmac.digest(_QUIC_V1_SALT, dcid, "sha256"), "client in", 32)
        key, iv, hp = (_expand_label(secret, f"quic {label}", n) for label, n in (("key", 16), ("iv", 12), ("hp", 16)))
        enc = Cipher(algorithms.AES(hp), modes.ECB()).encryptor()  # noqa: S305 - QUIC header protection is AES-ECB
        mask = enc.update(datagram[p + 4 : p + 20]) + enc.finalize()
        first = datagram[0] ^ (mask[0] & 0x0F)
        pn_len = (first & 0x03) + 1
        pn = bytes(a ^ b for a, b in zip(datagram[p : p + pn_len], mask[1 : 1 + pn_len], strict=True))
        header = bytes([first]) + datagram[1:p] + pn
        nonce = bytes(a ^ b for a, b in zip(iv, int.from_bytes(pn, "big").to_bytes(12, "big"), strict=True))
        plain = AESGCM(key).decrypt(nonce, datagram[p + pn_len : p + length], header)
    except Exception:  # noqa: BLE001 - anything unparsable or undecryptable is not a client's Initial
        return None
    frames: dict[int, bytes] = {}
    q = 0
    while q < len(plain):
        typ = plain[q]
        if typ in (0, 1):  # PADDING, PING
            q += 1
        elif typ == 6:  # CRYPTO
            offset, q = _varint(plain, q + 1)
            size, q = _varint(plain, q)
            frames[offset] = plain[q : q + size]
            q += size
        else:
            break  # an Initial of a client carries no other frame before its ClientHello
    return dcid, frames


class QuicHellos:
    """ClientHellos of QUIC clients, from their Initial packets (`datagram()` each one a server receives); a
    ClientHello with a post-quantum key share spans several. `fingerprints` maps the client's first destination
    connection ID to the TLS fields of tls.peet.ws' QUIC answer (ja3, ja3_hash, ja4 with "q", and the QUIC transport
    parameter IDs in order), every field of the ClientHello, the parameters' values, and how the client packs its
    Initial (datagram sizes, connection ID lengths, the CRYPTO frames in the order sent)."""

    def __init__(self) -> None:
        self._crypto: dict[bytes, dict[int, bytes]] = {}
        self._packets: dict[bytes, dict[str, Any]] = {}
        self.fingerprints: dict[bytes, dict[str, Any]] = {}

    def datagram(self, data: bytes) -> None:
        got = quic_initial(data)
        if got is None or got[0] in self.fingerprints:
            return
        dcid, frames = got
        for held in (self._crypto, self._packets):  # hellos that never became whole: at most 1024, the oldest go
            while len(held) >= 1024 and dcid not in held:
                held.pop(next(iter(held)))
        seen = self._packets.setdefault(dcid, {"version": data[1:5].hex(), "destination_id_length": len(dcid),
                                               "source_id_length": data[6 + len(dcid)], "datagrams": [],
                                               "crypto_frames": []})  # fmt: skip
        seen["datagrams"].append(len(data))
        seen["crypto_frames"].append([[offset, len(part)] for offset, part in frames.items()])
        parts = self._crypto.setdefault(dcid, {})
        parts.update(frames)
        stream, at = b"", 0
        while at in parts:
            stream += parts[at]
            at += len(parts[at])
        if len(stream) < 4 or len(stream) < 4 + int.from_bytes(stream[1:4], "big"):
            return  # the rest of the ClientHello is in a later packet
        hello = stream[: 4 + int.from_bytes(stream[1:4], "big")]
        record = b"\x16\x03\x01" + struct.pack(">H", len(hello)) + hello
        h = parse_client_hello(record)
        j3 = ja3(h)
        self.fingerprints[dcid] = {"ja3": j3, "ja3_hash": hashlib.md5(j3.encode(), usedforsecurity=False).hexdigest(),
                                   "ja4": ja4(h, "q"), "transport_parameters": h["quic_parameters"],
                                   "transport_values": h["quic_values"], "hello": hello_fields(h),
                                   "initial": self._packets.pop(dcid)}  # fmt: skip
        del self._crypto[dcid]


def _hpack_int(b: bytes, p: int, prefix: int) -> tuple[int, int]:
    mask = (1 << prefix) - 1
    v, p = b[p] & mask, p + 1
    if v == mask:
        shift = 0
        while True:
            v, p, shift = v + ((b[p] & 0x7F) << shift), p + 1, shift + 7
            if not b[p - 1] & 0x80:
                break
    return v, p


def pseudo_order(block: bytes) -> str:
    """The pseudo-header order of a request's first HPACK header block ("m,a,s,p"); names come from the static
    table, so no Huffman decoding is needed (values are skipped)."""
    order, p = [], 0
    while p < len(block):
        b = block[p]
        if b & 0x80:
            idx, p = _hpack_int(block, p, 7)
        elif b & 0xE0 == 0x20:  # dynamic table size update
            _, p = _hpack_int(block, p, 5)
            continue
        else:
            idx, p = _hpack_int(block, p, 6 if b & 0x40 else 4)
            if idx == 0:
                break  # a literal name: pseudo-headers are always in the static table
            n, p = _hpack_int(block, p, 7)
            p += n  # the value
        if idx not in _PSEUDO:
            break  # pseudo-headers come first
        order.append(_PSEUDO[idx])
    return ",".join(order)


def _frame(typ: int, flags: int, stream: int, payload: bytes = b"") -> bytes:
    return struct.pack(">I", len(payload))[1:] + bytes([typ, flags]) + struct.pack(">I", stream) + payload


def _read_frame(f: Any) -> tuple[int, int, int, bytes] | None:
    head = f.read(9)
    if len(head) < 9:
        return None
    size = int.from_bytes(head[:3], "big")
    return head[3], head[4], struct.unpack(">I", head[5:])[0] & 0x7FFFFFFF, f.read(size)


def _hpack_len(n: int) -> bytes:
    """An HPACK string length (7-bit prefix, no Huffman)."""
    if n < 127:
        return bytes([n])
    out, n = [127], n - 127
    while n >= 128:
        out.append(n % 128 | 128)
        n //= 128
    return bytes([*out, n])


def _literal(name: str, value: str) -> bytes:
    """A header field without indexing, with a literal name (RFC 7541 6.2.2)."""
    return b"\x00" + _hpack_len(len(name)) + name.encode() + _hpack_len(len(value)) + value.encode("latin-1")


def _decoder() -> Any:
    """An HPACK decoder (the `hpack` package), or None where it is not installed: then no header list."""
    try:
        import hpack  # type: ignore[import-untyped]
    except ImportError:
        return None
    return hpack.Decoder()


# A page on the visitor's own loopback: LDS's verify page of a Device Lab session (http://127.0.0.1:<port>/lab.html),
# which reads the same echo as the device's capture did. The answer is that visitor's own handshake only.
_LOOPBACK_ORIGIN = re.compile(r"http://(127\.0\.0\.1|localhost)(:\d{1,5})?")


def _cors(echo: Any, origin: str | None) -> list[tuple[str, str]]:
    """The answer's CORS headers: the request's Origin when the echo allows it (TlsEcho.cors_origins, and a loopback
    page's with TlsEcho.loopback_origins)."""
    allowed = getattr(echo, "cors_origins", ())
    out = [("cache-control", "no-store")] if allowed else []
    loopback = bool(origin) and getattr(echo, "loopback_origins", False) and _LOOPBACK_ORIGIN.fullmatch(origin or "")
    if origin and (origin in allowed or loopback):
        out += [("access-control-allow-origin", origin), ("vary", "Origin")]
    return out


def _header(name: str, value: str) -> list[str]:
    """Preserve name and order without returning credentials in the capture."""
    return [name, "" if name.lower() in {"authorization", "proxy-authorization", "cookie"} else value]


def _serve_h2(
    conn: ssl.SSLSocket,
    f: Any,
    fingerprint: dict[str, Any],
    echo: Any,
    extra: Callable[[], dict[str, Any]] | None = None,
) -> None:
    if f.read(len(_PREFACE)) != _PREFACE:
        return
    conn.sendall(_frame(4, 0, 0))  # our (empty) SETTINGS
    settings, window, priority, decoder = "", "00", [], _decoder()
    first_order = ""  # without hpack: the connection's first request, whose block names every pseudo-header statically
    block, stream_of = b"", 0  # a HEADERS block still waiting for its CONTINUATION frames
    # the client's frames up to its first request, in order ([type, stream]): a later request on the connection adds
    # none; and the priority its HEADERS frame carries (RFC 7540 6.2)
    frames: list[list[int]] = []
    opened = False
    headers_priority: dict[str, Any] | None = None
    while (fr := _read_frame(f)) is not None:
        typ, flags, stream, data = fr
        if not opened and len(frames) < 16 and not (typ == 4 and flags & 1):  # the SETTINGS ACK races the request
            frames.append([typ, stream])
        opened = opened or typ == 1
        if typ == 4 and not flags & 1 and not settings:  # the client's first SETTINGS
            settings = ";".join(f"{k}:{v}" for k, v in struct.iter_unpack(">HI", data))
            conn.sendall(_frame(4, 1, 0))
        elif typ == 8 and stream == 0 and window == "00":
            window = str(struct.unpack(">I", data)[0] & 0x7FFFFFFF)
        elif typ == 2:
            dep, weight = struct.unpack(">IB", data[:5])
            priority.append(f"{stream}:{dep >> 31}:{dep & 0x7FFFFFFF}:{weight + 1}")
        elif typ == 6 and not flags & 1:
            conn.sendall(_frame(6, 1, 0, data))  # PING ACK
        elif typ in (1, 9):  # HEADERS, then CONTINUATION until END_HEADERS
            if typ == 1:
                if flags & 0x8 and (not data or data[0] >= len(data)):
                    return  # invalid pad length
                part = data[1 : len(data) - data[0]] if flags & 0x8 else data
                headers_priority = None
                if flags & 0x20 and len(part) >= 5:
                    dep, weight = struct.unpack(">IB", part[:5])
                    headers_priority = {"exclusive": bool(dep >> 31), "depends_on": dep & 0x7FFFFFFF,
                                        "weight": weight + 1}  # fmt: skip
                block, stream_of = (part[5:] if flags & 0x20 else part), stream  # priority fields
            else:
                block += data
            if not flags & 0x4:
                continue
            headers = None
            if decoder is not None:
                with contextlib.suppress(Exception):  # a malformed block: no list, the fingerprint still answers
                    headers = [_header(str(k), str(v)) for k, v in decoder.decode(block)]
            if any(k == ":path" and v.startswith(CLOSED_PATH) for k, v in headers or []):
                return
            # the decoded names when there are (a pseudo-header the connection indexed earlier is in the dynamic
            # table, which the static-table reading cannot name: Chrome's :authority on a second request)
            order = ",".join(k[1] for k, _ in headers if k.startswith(":")) if headers else ""
            order = order or first_order or pseudo_order(block)
            first_order = first_order or order
            akamai = f"{settings}|{window}|{','.join(priority) or '0'}|{order}"
            hashed = hashlib.md5(akamai.encode(), usedforsecurity=False).hexdigest()
            echo.requests += 1
            http2: dict[str, Any] = {"akamai_fingerprint": akamai, "akamai_fingerprint_hash": hashed}
            if headers is not None:
                http2.update(settings=settings, window_update=window, priority=priority, headers=headers,
                             pseudo_order=order, headers_priority=headers_priority, frames=frames)  # fmt: skip
            body = _body({**fingerprint, "http_version": "h2"}, http2, extra() if extra else None)
            ctype = b"application/json"
            out = b"\x88" + b"\x0f\x10" + bytes([len(ctype)]) + ctype  # :status 200, content-type (static 31)
            if getattr(echo, "alt_svc", ""):
                out += _literal("alt-svc", echo.alt_svc)
            origin = next((v for k, v in headers or [] if k == "origin"), None)
            allowed: tuple[str, ...] = getattr(echo, "cors_origins", ())
            if headers is None and len(allowed) == 1:
                origin = allowed[0]  # no hpack, no headers read: the one page origin there is
            for k, v in _cors(echo, origin):
                out += _literal(k, v)
            conn.sendall(_frame(1, 0x4, stream_of, out) + _frame(0, 0x1, stream_of, body))
        elif typ == 7:  # GOAWAY
            return


def _body(fingerprint: dict[str, Any], http2: dict[str, Any] | None, extra: dict[str, Any] | None = None) -> bytes:
    out = {"http_version": fingerprint.pop("http_version"), "tls": fingerprint}
    if http2:
        out["http2"] = http2
    return json.dumps({**out, **(extra or {})}).encode()


# ---- the SYN of a connection (p0f, JA4T) -----------------------------------------------------------------------
_OPT = {0: "eol", 1: "nop", 2: "mss", 3: "ws", 4: "sok", 5: "sack", 8: "ts"}


def parse_syn(packet: bytes, port: int) -> tuple[tuple[str, int], dict[str, Any]] | None:
    """((source address, source port), fields) of an IPv4 TCP SYN to `port` (a raw socket's packet: IP header on),
    else None. The fields p0f and JA4T read: TTL (and the initial TTL it was likely sent with), DF, IP ID, window,
    the options in order with MSS, window scale, SACK and timestamps."""
    if len(packet) < 40 or packet[0] >> 4 != 4 or packet[9] != 6:
        return None
    ihl = (packet[0] & 0x0F) * 4
    tcp = packet[ihl:]
    if len(tcp) < 20:
        return None
    sport, dport = struct.unpack_from(">HH", tcp)
    flags, doff = tcp[13], (tcp[12] >> 4) * 4
    if dport != port or flags & 0x12 != 0x02:  # SYN without ACK
        return None
    ttl, ip_id, frag = packet[8], struct.unpack_from(">H", packet, 4)[0], struct.unpack_from(">H", packet, 6)[0]
    opts, layout, kinds, mss, wscale, ts, q = tcp[20:doff], [], [], None, None, None, 0
    while q < len(opts):
        kind = opts[q]
        if kind == 0:
            layout.append(f"eol+{len(opts) - q - 1}")
            kinds += ["0"] * (len(opts) - q)  # JA4T counts the end of list and each padding byte (FoxIO: ...-8-4-0-0)
            break
        kinds.append(str(kind))
        if kind == 1:
            layout.append("nop")
            q += 1
            continue
        size = opts[q + 1] if q + 1 < len(opts) else 0
        if size < 2:
            break
        body = opts[q + 2 : q + size]
        if kind == 2 and len(body) == 2:
            mss = struct.unpack(">H", body)[0]
        elif kind == 3 and len(body) == 1:
            wscale = body[0]
        elif kind == 8 and len(body) == 8:
            ts = struct.unpack(">II", body)
        layout.append(_OPT.get(kind, f"?{kind}"))
        q += size
    initial = next(t for t in (32, 64, 128, 255) if ttl <= t)
    df = bool(frag & 0x4000)
    quirks = [q for q, on in (("df", df), ("id+", df and ip_id != 0), ("id-", not df and ip_id == 0),
                              ("ts1-", ts is not None and ts[0] == 0), ("ts2+", ts is not None and ts[1] != 0),
                              ("ecn", bool(flags & 0xC0))) if on]  # fmt: skip
    window = struct.unpack_from(">H", tcp, 14)[0]
    fields = {
        # the IP header's DSCP and ECN bits, the packet's and the options' size, and the SYN's ECN flags: classic ECN
        # sets CWR and ECE, accurate ECN AE too
        "tos": packet[1], "length": struct.unpack_from(">H", packet, 2)[0], "options_length": len(opts),
        "ecn_flags": [name for name, on in (("ae", tcp[12] & 1), ("cwr", flags & 0x80), ("ece", flags & 0x40)) if on],
        "ttl": ttl, "initial_ttl": initial, "distance": initial - ttl, "df": df, "ip_id": ip_id, "window": window,
        "mss": mss, "window_scale": wscale, "options": layout, "timestamps": ts is not None,
        "p0f": f"4:{initial}+{initial - ttl}:0:{mss if mss is not None else '*'}:{window},"
               f"{wscale if wscale is not None else '*'}:{','.join(layout)}:{','.join(quirks)}:0",
        "ja4t": f"{window}_{'-'.join(kinds)}_{'00' if mss is None else mss}_{'00' if wscale is None else wscale}",
    }  # fmt: skip
    return (socket.inet_ntoa(packet[12:16]), sport), fields


# a request under this path gets no answer, only the end of its connection: what a page is told then (messages.js)
CLOSED_PATH = "/closed/"


class _Recent:
    """What arrived per key in the last minute (at most 4096 keys): the connection a request came on, matched later."""

    def __init__(self) -> None:
        self._seen: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            now = time.monotonic()
            self._seen.pop(key, None)  # the newest is the last
            if len(self._seen) >= 4096:
                self._seen = {k: v for k, v in self._seen.items() if now - v[0] < 60}
            while len(self._seen) >= 4096:  # all of them recent: the oldest goes
                del self._seen[next(iter(self._seen))]
            self._seen[key] = (now, value)

    def get(self, key: Any, since: float = 0.0) -> Any:
        """The value of `key` if it arrived in the last minute and not before `since` (time.monotonic())."""
        with self._lock:
            got = self._seen.get(key)
        return got[1] if got and time.monotonic() - got[0] < 60 and got[0] >= since else None

    def count(self, first: Any) -> int:
        """How many keys (first, ...) arrived in the last minute."""
        now = time.monotonic()
        with self._lock:
            return sum(k[0] == first and now - t < 60 for k, (t, _) in self._seen.items())


class TlsEcho:
    """The echo on `host` (loopback by default), presenting a self-signed certificate for `name` (and 127.0.0.1);
    `cert_pem` is what a client must trust. `requests` counts the requests it answered. `alt_svc`: every answer
    advertises HTTP/3 on the same port (Alt-Svc), for an HTTP/3 echo there on UDP (tests/h3_echo.py).

    For the capture page: `port`, `cert_file`/`key_file` (re-read when the files change), `cors_origins` (the
    origins whose requests get CORS headers), `loopback_origins` (a page on the visitor's own http://127.0.0.1 or
    localhost gets them too: the verify page of a Device Lab session, which compares its echo with the device's),
    `quic` (Alt-Svc h3 and a UDP socket that reads QUIC Initials, never
    answering them: the browser falls back to TCP) and `syn` (a raw IPv4 socket for the SYN of each connection)."""

    def __init__(
        self,
        name: str = "localhost",
        host: str = "127.0.0.1",
        *,
        alt_svc: bool = False,
        port: int = 0,
        cert_file: str | None = None,
        key_file: str | None = None,
        cors_origins: tuple[str, ...] = (),
        quic: bool = False,
        syn: bool = False,
        loopback_origins: bool = False,
    ) -> None:
        self.loopback_origins = loopback_origins
        self.cert_file, self.key_file, self._cert_mtime = cert_file, key_file, 0.0
        if cert_file and key_file:
            self.cert_pem = Path(cert_file).read_bytes()
            self._ctx = self._load()
        else:
            from lds.diagnostics.testlab import self_signed, server_ssl  # only the testlab's self-signed mode

            self.cert_pem, self.key_pem = self_signed(name)
            self._ctx = server_ssl(self.cert_pem, self.key_pem)
            self._ctx.set_alpn_protocols(["h2", "http/1.1"])
        self.cors_origins = tuple(cors_origins)
        self.requests = 0
        echo = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                echo._handle(self.request, self.client_address)

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
            request_queue_size = 64  # a page's parallel fetches and other devices at once

        self._server = Server((host, port), Handler)
        self.port = int(self._server.server_address[1])
        self.alt_svc = f'h3=":{self.port}"; ma=86400' if alt_svc or quic else ""
        self.syns, self.quics, self.clients = _Recent(), _Recent(), _Recent()
        if syn:
            raw = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_TCP)  # CAP_NET_RAW
            threading.Thread(target=self._read_syns, args=(raw,), name="lds-echo-syn", daemon=True).start()
        if quic:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind((host, self.port))
            threading.Thread(target=self._read_quic, args=(udp,), name="lds-echo-quic", daemon=True).start()
        threading.Thread(target=self._server.serve_forever, name="lds-tls-echo", daemon=True).start()

    def _load(self) -> ssl.SSLContext:
        assert self.cert_file and self.key_file
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert_file, self.key_file)
        ctx.set_alpn_protocols(["h2", "http/1.1"])
        self._cert_mtime = Path(self.cert_file).stat().st_mtime
        return ctx

    def _context(self) -> ssl.SSLContext:
        """The context; a renewed certificate file (Let's Encrypt) is loaded on the next connection."""
        if self.cert_file and Path(self.cert_file).stat().st_mtime != self._cert_mtime:
            with contextlib.suppress(OSError, ssl.SSLError):  # a half-written renewal: the old one until it is whole
                self._ctx = self._load()
        return self._ctx

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _read_syns(self, raw: socket.socket) -> None:
        while True:
            with contextlib.suppress(OSError, struct.error, IndexError, StopIteration):
                if got := parse_syn(raw.recv(65535), self.port):
                    self.syns.put(got[0], got[1])

    def _read_quic(self, udp: socket.socket) -> None:
        hellos, owner = QuicHellos(), dict[bytes, str]()
        while True:
            with contextlib.suppress(Exception):  # a datagram that is no QUIC Initial, or a broken one: next
                data, addr = udp.recvfrom(65535)
                if (got := quic_initial(data)) is not None:
                    owner.setdefault(got[0], addr[0])
                hellos.datagram(data)
                for dcid, fp in list(hellos.fingerprints.items()):
                    if dcid in owner:
                        self.quics.put(owner.pop(dcid), fp)
                        del hellos.fingerprints[dcid]

    def _extra(self, peer: tuple[str, int] | None, since: float = 0.0) -> dict[str, Any]:
        """The connection's SYN and the QUIC hello its address sent since the connection began: a QUIC Initial is
        matched by address only, so an earlier browser behind the same address (a home network's NAT) is not taken.
        Two at once cannot be told apart: address_ja4s is how many different TLS fingerprints (JA4) the address had in
        the last minute. More than 1: the QUIC hello may be another browser's; 1 does not prove it is this one's (two
        devices with the same browser share a JA4)."""
        if peer is None or not (self.cors_origins or self.alt_svc):
            return {}
        quic = self.quics.get(peer[0], since)
        if quic is not None:
            quic = {**quic, "address_ja4s": self.clients.count(peer[0])}
        return {"tcp": self.syns.get((peer[0], peer[1])), "quic": quic}

    def _handle(self, sock: socket.socket, peer: tuple[str, int] | None = None) -> None:
        began = time.monotonic()
        sock.settimeout(30)
        hello, deadline = b"", time.monotonic() + 30
        with contextlib.suppress(OSError):  # peek the whole first record; the TLS handshake then reads it
            while len(hello) < 5 or len(hello) < 5 + int.from_bytes(hello[3:5], "big"):
                more = sock.recv(65536, socket.MSG_PEEK)
                if not more or (len(more) == len(hello) and time.monotonic() > deadline):
                    return
                if len(more) == len(hello):
                    # a ClientHello split across TCP segments (~1.8 KB with an ML-KEM share): the rest is on its way.
                    # A peek returns at once while unread bytes wait (select too, MSG_WAITALL is ignored): poll.
                    time.sleep(0.01)
                hello = more
        if hello[:1] != b"\x16":
            return
        try:
            h = parse_client_hello(hello)
            tls = self._context().wrap_socket(sock, server_side=True)
        except (ssl.SSLError, OSError, struct.error, IndexError):
            return
        j3 = ja3(h)
        fp: dict[str, Any] = {"ja3": j3, "ja3_hash": hashlib.md5(j3.encode(), usedforsecurity=False).hexdigest(),
                              "ja4": ja4(h)}  # fmt: skip
        if peer is not None:
            self.clients.put((peer[0], fp["ja4"]), True)
        if self.cors_origins:  # the capture page's answer: every field in the order sent
            fp.update(ja4_r=ja4_r(h), **hello_fields(h))
        f = tls.makefile("rb")
        with contextlib.suppress(OSError):
            if tls.selected_alpn_protocol() == "h2":
                _serve_h2(tls, f, fp, self, lambda: self._extra(peer, began))
            elif (request := f.readline()) and f" {CLOSED_PATH}".encode() not in request:
                headers = []
                while (line := f.readline()) not in (b"\r\n", b"\n", b""):
                    k, _, v = line.decode("latin-1").rstrip("\r\n").partition(":")
                    headers.append(_header(k, v.strip()))
                self.requests += 1
                extra = {**self._extra(peer, began), "http1": {"headers": headers}} if self.cors_origins else None
                body = _body({**fp, "http_version": "HTTP/1.1"}, None, extra)
                alt = f"Alt-Svc: {self.alt_svc}\r\n".encode() if self.alt_svc else b""
                origin = next((v for k, v in headers if k.lower() == "origin"), None)
                cors = "".join(f"{k}: {v}\r\n" for k, v in _cors(self, origin)).encode()
                tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n" + alt + cors
                            + b"Content-Length: %d\r\n\r\n" % len(body) + body)  # fmt: skip
        with contextlib.suppress(OSError):
            tls.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="The capture page's network echo: TLS, HTTP/2, headers, SYN, QUIC.")
    p.add_argument("--host", default="0.0.0.0")  # noqa: S104 (a public echo by design)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--cert", required=True, help="certificate chain file (PEM)")
    p.add_argument("--key", required=True, help="private key file (PEM)")
    p.add_argument("--origin", action="append", default=[], help="an origin whose requests get CORS headers")
    p.add_argument("--quic", action="store_true", help="advertise h3 and read QUIC Initials on UDP")
    p.add_argument("--syn", action="store_true", help="record each connection's SYN (CAP_NET_RAW)")
    p.add_argument(
        "--loopback-origins",
        action="store_true",
        help="also answer pages on http://127.0.0.1 or localhost (LDS's Device Lab verify page)",
    )
    a = p.parse_args(argv)
    echo = TlsEcho(host=a.host, port=a.port, cert_file=a.cert, key_file=a.key, cors_origins=tuple(a.origin),
                   quic=a.quic, syn=a.syn, loopback_origins=a.loopback_origins)  # fmt: skip
    print(f"lds network echo on {a.host}:{echo.port} (quic={a.quic}, syn={a.syn})", flush=True)
    threading.Event().wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
