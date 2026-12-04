"""SOCKS5 UDP ASSOCIATE client (RFC 1928 §7)."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import struct
from dataclasses import dataclass, field

from lds.core.errors import LdsError
from lds.network.gateway import is_local_destination
from lds.network.proxies.dialers import Connector, DialError, encode_socks5_addr, socks5_handshake, socks5_request


@dataclass
class _Proto(asyncio.DatagramProtocol):
    queue: asyncio.Queue[bytes] = field(default_factory=lambda: asyncio.Queue(256))
    error: Exception | None = None
    source: tuple[str, int] | None = None  # the relay: datagrams from any other address are dropped
    foreign: int = 0

    def datagram_received(self, data: bytes, addr: tuple[str, int] | object) -> None:
        if self.source is not None and not _same_endpoint(addr, self.source):
            self.foreign += 1
            return
        if not self.queue.full():
            self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        self.error = exc


def _same_endpoint(addr: object, want: tuple[str, int]) -> bool:
    if not isinstance(addr, tuple) or len(addr) < 2:
        return False
    try:
        a, b = ipaddress.ip_address(str(addr[0]).split("%", 1)[0]), ipaddress.ip_address(want[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a == b and addr[1] == want[1]


def parse_udp_header(data: bytes) -> tuple[str, int, bytes]:
    if len(data) < 4 or data[0:2] != b"\x00\x00":
        raise DialError("socks_protocol", "bad SOCKS5 UDP header")
    if data[2] != 0:
        raise DialError("socks_protocol", "fragmented SOCKS5 UDP datagrams are not supported")
    atyp, pos = data[3], 4
    try:
        if atyp == 1:
            host, pos = str(ipaddress.IPv4Address(data[pos : pos + 4])), pos + 4
        elif atyp == 4:
            host, pos = str(ipaddress.IPv6Address(data[pos : pos + 16])), pos + 16
        elif atyp == 3:
            ln = data[pos]
            host, pos = data[pos + 1 : pos + 1 + ln].decode("idna"), pos + 1 + ln
        else:
            raise DialError("socks_protocol", f"bad SOCKS5 UDP address type {atyp}")
    except (ValueError, IndexError) as e:  # a short address or a name that is not IDNA
        raise DialError("socks_protocol", "truncated or malformed SOCKS5 UDP header") from e
    if len(data) < pos + 2:
        raise DialError("socks_protocol", "truncated SOCKS5 UDP header")
    (port,) = struct.unpack("!H", data[pos : pos + 2])
    return host, port, data[pos + 2 :]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class Socks5UdpSession:
    """One UDP association; it lives as long as the TCP control connection (RFC 1928)."""

    def __init__(
        self,
        control: tuple[asyncio.StreamReader, asyncio.StreamWriter],
        transport: asyncio.DatagramTransport,
        proto: _Proto,
        relay: tuple[str, int],
    ) -> None:
        self._control = control
        self._transport = transport
        self._proto = proto
        self.relay = relay
        self._ended = asyncio.ensure_future(self._watch(control[0]))

    @staticmethod
    async def _watch(reader: asyncio.StreamReader) -> None:
        """Returns when the proxy ends the association: its control connection closes or breaks."""
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            while await reader.read(4096):
                pass

    @classmethod
    async def open(
        cls,
        proxy_host: str,
        proxy_port: int,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10,
        *,
        tcp_connector: Connector | None = None,
        udp_connector: Connector | None = None,
    ) -> Socks5UdpSession:
        """Connectors (lds-helper) open the control connection and the relay socket outside a profile namespace."""
        try:
            if tcp_connector is not None:
                sock = await asyncio.wait_for(tcp_connector(proxy_host, proxy_port), timeout)
                reader, writer = await asyncio.open_connection(sock=sock)
            else:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy_host, proxy_port), timeout)
        except (OSError, TimeoutError) as e:
            raise DialError("connect_failed", f"SOCKS5 proxy unreachable: {e}") from e
        try:
            await asyncio.wait_for(socks5_handshake(reader, writer, username, password), timeout)
            any_addr = "0.0.0.0"  # noqa: S104 - RFC 1928: DST.ADDR of UDP ASSOCIATE when the client port is unknown
            bnd_host, bnd_port = await asyncio.wait_for(socks5_request(reader, writer, 3, any_addr, 0), timeout)
            if not 0 < bnd_port < 65536:
                raise DialError("socks_protocol", f"the proxy announced UDP relay port {bnd_port}")
            loop = asyncio.get_running_loop()
            if not _is_ip(bnd_host) and udp_connector is None:  # a name (RFC 1928 allows it): resolved here
                infos = await asyncio.wait_for(loop.getaddrinfo(bnd_host, bnd_port, type=socket.SOCK_DGRAM), timeout)
                bnd_host = str(infos[0][4][0])
            peer = writer.get_extra_info("peername")
            proxy_addr = str(peer[0]).split("%", 1)[0] if peer else proxy_host
            if _is_ip(bnd_host) and is_local_destination(bnd_host):
                # "Any", or an address on the proxy's own side (NAT, loopback): RFC 1928 leaves it to the client;
                # the proxy's own address is the only one that can mean it, and never this host's network.
                bnd_host = proxy_addr
            if udp_connector is not None:  # lds-helper resolves a name and refuses local addresses as root
                usock = await udp_connector(bnd_host, bnd_port)
                bnd_host = str(usock.getpeername()[0])  # the address the helper resolved and checked
                transport, proto = await loop.create_datagram_endpoint(_Proto, sock=usock)
            else:
                transport, proto = await loop.create_datagram_endpoint(_Proto, remote_addr=(bnd_host, bnd_port))
            proto.source = (bnd_host.split("%", 1)[0], bnd_port)
        except TimeoutError as e:
            writer.close()
            raise DialError("timeout", "SOCKS5 UDP ASSOCIATE timed out") from e
        except DialError:
            writer.close()
            raise
        except LdsError as e:  # lds-helper refused the relay address
            writer.close()
            raise DialError(e.code, e.message, hint=e.hint) from e
        except ValueError as e:  # a relay name that is not IDNA
            writer.close()
            raise DialError("socks_protocol", f"bad SOCKS5 UDP ASSOCIATE reply: {e}") from e
        except OSError as e:  # the control connection broke, the relay name did not resolve, or no route to it
            writer.close()
            raise DialError("udp_relay_unreachable", f"SOCKS5 UDP ASSOCIATE: {e}") from e
        except BaseException:
            writer.close()
            raise
        return cls((reader, writer), transport, proto, (bnd_host, bnd_port))

    def send(self, host: str, port: int, payload: bytes) -> None:
        self._transport.sendto(b"\x00\x00\x00" + encode_socks5_addr(host, port) + payload)

    async def recv(self, timeout: float = 5) -> tuple[str, int, bytes]:
        """The next datagram; DialError "udp_closed" once the proxy ended the association and none is left."""
        queue = self._proto.queue
        if queue.empty() and not self._ended.done():
            get = asyncio.ensure_future(queue.get())
            try:
                await asyncio.wait({get, self._ended}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            finally:
                get.cancel()  # nothing when it is done; a cancelled get leaves its datagram in the queue
            if get.done():  # it finished before the cancel: the datagram is this call's
                return parse_udp_header(get.result())
        if not queue.empty():
            return parse_udp_header(queue.get_nowait())
        if self._ended.done():
            raise DialError("udp_closed", "the SOCKS5 proxy ended the UDP association (its TCP connection closed)")
        raise DialError(
            "udp_timeout",
            "no UDP reply through the SOCKS5 relay",
            hint="the proxy may accept UDP ASSOCIATE but not relay UDP, or the target is down",
        )

    async def close(self) -> None:
        self._ended.cancel()
        self._transport.close()
        _r, w = self._control
        w.close()
        with contextlib.suppress(Exception):
            await w.wait_closed()
