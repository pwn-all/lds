"""The namespace side of a WebKit session's TCP request (WebKit 0082): serve_udp_requests answers b"t" with
a TCP connection made where it runs (the session's namespace): through the namespace's gateway (a SOCKS5 CONNECT) when
the proxy has one, else straight out; a refusal comes back as a message, never a socket."""

import socket
import sys
import threading

import pytest

from lds.runtime import tls_proxy

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="unix sockets with SCM_RIGHTS (Linux, macOS)")


def echo_server() -> tuple[socket.socket, int]:
    srv = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.sendall(conn.recv(100).upper())

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def socks5_gateway(seen: list[tuple[str, int]], refuse: bool = False) -> tuple[socket.socket, int]:
    """A SOCKS5 CONNECT server standing in for the namespace's gateway: it records the destination and connects there."""
    srv = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            conn.recv(3)
            conn.sendall(b"\x05\x00")
            head = conn.recv(4)
            host = socket.inet_ntoa(conn.recv(4)) if head[3] == 1 else conn.recv(conn.recv(1)[0]).decode()
            port = int.from_bytes(conn.recv(2), "big")
            seen.append((host, port))
            if refuse:
                conn.sendall(b"\x05\x02\x00\x01" + bytes(6))
                conn.close()
                continue
            up = socket.create_connection(("127.0.0.1", port))
            conn.sendall(b"\x05\x00\x00\x01" + bytes(6))
            up.sendall(conn.recv(100))
            conn.sendall(up.recv(100))
            up.close()
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1]


def test_a_tcp_request_gets_a_connection_made_in_the_namespace(tmp_path):
    echo, eport = echo_server()
    seen: list[tuple[str, int]] = []
    gw, gport = socks5_gateway(seen)
    no_gw, ngport = socks5_gateway([], refuse=True)
    proxy = tls_proxy.TlsProxy(ca_dir=tmp_path / "ca", impersonate="safari270")
    direct = tls_proxy.TlsProxy(ca_dir=tmp_path / "ca2", impersonate="safari270")  # a tunnel's namespace: no gateway
    refusing = tls_proxy.TlsProxy(ca_dir=tmp_path / "ca3", impersonate="safari270")
    proxy.upstream, refusing.upstream = f"socks5h://127.0.0.1:{gport}", f"socks5h://127.0.0.1:{ngport}"
    paths = [tmp_path / name for name in ("gw.sock", "direct.sock", "refuse.sock")]
    for path, p in zip(paths, (proxy, direct, refusing), strict=True):
        tls_proxy.serve_udp_requests(path, p)
    try:
        for path in paths[:2]:
            with tls_proxy.namespace_tcp_socket(path, "127.0.0.1", eport) as s:
                s.sendall(b"turn")
                assert s.recv(10) == b"TURN"
        assert seen == [("127.0.0.1", eport)]  # the gateway's namespace dialed through it, the tunnel's straight out
        with pytest.raises(OSError, match="SOCKS5 reply 2"):
            tls_proxy.namespace_tcp_socket(paths[2], "127.0.0.1", eport)
        with pytest.raises(OSError):  # nothing listens there: the namespace's own connection fails
            tls_proxy.namespace_tcp_socket(paths[1], "127.0.0.1", 1)
    finally:
        for srv in (echo, gw, no_gw):
            srv.close()
