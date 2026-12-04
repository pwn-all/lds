"""An offline HTTP/3 echo for the tests (aioquic, the 'dev' extra): answers every h3 request on UDP with its QUIC
fingerprint (the TLS fields of the client's Initial packets, lds.diagnostics.tls_echo.QuicHellos) and its HTTP/3
SETTINGS, and the same port on TCP (lds.diagnostics.tls_echo.TlsEcho, h2/HTTP/1.1) advertises it with Alt-Svc, as a
site that offers HTTP/3 does. `udp_peers` lists the addresses QUIC datagrams came from."""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import threading
from pathlib import Path
from typing import Any

from aioquic.asyncio import QuicConnectionProtocol
from aioquic.asyncio.server import QuicServer
from aioquic.h3.connection import H3_ALPN, H3Connection
from aioquic.h3.events import HeadersReceived
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.events import ProtocolNegotiated

from lds.diagnostics import tls_echo


class H3Echo:
    def __init__(self, name: str = "localhost", host: str = "127.0.0.1") -> None:
        self.tcp = tls_echo.TlsEcho(name, host, alt_svc=True)  # binds the port; the h3 side takes the same on UDP
        self.port, self.cert_pem = self.tcp.port, self.tcp.cert_pem
        self.hellos = tls_echo.QuicHellos()
        self.udp_peers: list[tuple[str, int]] = []
        self.requests = 0
        self._loop = asyncio.new_event_loop()
        ready = threading.Event()
        threading.Thread(target=self._run, args=(host, ready), name="lds-h3-echo", daemon=True).start()
        ready.wait(10)

    def _run(self, host: str, ready: threading.Event) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._start(host))
        ready.set()
        self._loop.run_forever()

    async def _start(self, host: str) -> None:
        echo = self
        config = QuicConfiguration(is_client=False, alpn_protocols=H3_ALPN)
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp, "c.pem"), Path(tmp, "k.pem")
            cert.write_bytes(self.cert_pem)
            key.write_bytes(self.tcp.key_pem)
            config.load_cert_chain(str(cert), str(key))

        class Server(QuicServer):
            def datagram_received(self, data: Any, addr: Any) -> None:
                echo.udp_peers.append((addr[0], addr[1]))
                echo.hellos.datagram(bytes(data))
                super().datagram_received(data, addr)

        class Protocol(QuicConnectionProtocol):
            h3: H3Connection | None = None

            def quic_event_received(self, event: Any) -> None:
                if isinstance(event, ProtocolNegotiated):
                    self.h3 = H3Connection(self._quic)
                if self.h3 is None:
                    return
                for ev in self.h3.handle_event(event):
                    if isinstance(ev, HeadersReceived):
                        echo.requests += 1
                        dcid = self._quic.original_destination_connection_id
                        tls = echo.hellos.fingerprints.get(dcid, {})
                        body = json.dumps(
                            {
                                "http_version": "h3",
                                "tls": tls,
                                "http3": {
                                    "settings": {
                                        str(k): v
                                        for k, v in (self.h3.received_settings or {}).items()
                                        if k % 0x1F != 0x21 % 0x1F  # GREASE (RFC 9114 §7.2.4.1): random per connection
                                    },
                                    "pseudo_headers": [k.decode() for k, _ in ev.headers if k.startswith(b":")],
                                },
                            }
                        ).encode()
                        self.h3.send_headers(ev.stream_id, [(b":status", b"200"), (b"content-type", b"application/json"),
                                                            (b"content-length", str(len(body)).encode())])  # fmt: skip
                        self.h3.send_data(ev.stream_id, body, end_stream=True)
                        self.transmit()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # aioquic's serve() would pick its own port
        sock.bind((host, self.port))
        self._transport, _ = await self._loop.create_datagram_endpoint(
            lambda: Server(configuration=config, create_protocol=Protocol), sock=sock
        )

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._transport.close)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self.tcp.close()
