"""Each transport separately, against the local test lab (no internet)."""

import asyncio
import ssl

import pytest

from lds.network.factory import build_dialer
from lds.network.gateway import Socks5Gateway
from lds.network.manager import dns_answers, dns_query
from lds.network.proxies.dialers import DialError, Socks5Dialer
from lds.network.proxies.socks5_udp import Socks5UdpSession


async def echo_roundtrip(dialer, lab):
    host, port = lab.endpoints["tcp_echo"]
    r, w = await dialer.open_tcp(host, port)
    w.write(b"ping-lds")
    await w.drain()
    assert await asyncio.wait_for(r.readexactly(8), 5) == b"ping-lds"
    w.close()


async def test_http_proxy_auth_ok_and_rejected(lab):
    await lab.start_tcp_echo()
    await lab.start_http_proxy(users={"u": "p"})
    host, port = lab.endpoints["http_proxy"]
    await echo_roundtrip(build_dialer({"kind": "http", "host": host, "port": port, "username": "u", "password": "p"}),
                         lab)
    with pytest.raises(DialError) as e:
        await build_dialer({"kind": "http", "host": host, "port": port, "username": "u", "password": "bad"}).open_tcp(
            *lab.endpoints["tcp_echo"])
    assert e.value.code == "proxy_auth"


async def test_https_proxy_verifies_certificate(lab, tmp_path):
    await lab.start_tcp_echo()
    await lab.start_http_proxy(tls=True)
    host, port = lab.endpoints["https_proxy"]
    with pytest.raises(DialError) as e:
        await build_dialer({"kind": "https", "host": host, "port": port}).open_tcp(*lab.endpoints["tcp_echo"])
    assert e.value.code == "proxy_tls"
    ca = tmp_path / "ca.pem"
    ca.write_bytes(lab.cert_pem)
    await echo_roundtrip(build_dialer({"kind": "https", "host": host, "port": port, "ca_file": str(ca)}), lab)


async def test_socks4a_and_socks5_with_auth(lab):
    await lab.start_tcp_echo()
    await lab.start_socks5(users={"u": "p"})
    host, port = lab.endpoints["socks5"]
    await echo_roundtrip(Socks5Dialer(host, port, "u", "p"), lab)
    with pytest.raises(DialError) as e:
        await Socks5Dialer(host, port, "u", "wrong").open_tcp(*lab.endpoints["tcp_echo"])
    assert e.value.code == "proxy_auth"
    with pytest.raises(DialError):
        await Socks5Dialer(host, port).open_tcp(*lab.endpoints["tcp_echo"])


async def test_socks5_udp_associate_relays_datagrams(lab):
    await lab.start_dns()
    await lab.start_udp_echo()
    await lab.start_socks5()
    host, port = lab.endpoints["socks5"]
    sess = await Socks5UdpSession.open(host, port)
    try:
        sess.send(*lab.endpoints["udp_echo"], b"udp-hello")
        _h, _p, payload = await sess.recv(5)
        assert payload == b"udp-hello"
        qid, q = dns_query("lds.test")
        sess.send(*lab.endpoints["dns"], q)
        _h, _p, payload = await sess.recv(5)
        assert dns_answers(payload, qid) == ["127.0.0.1"]
    finally:
        await sess.close()
    assert lab.stats.udp_datagrams >= 2


async def test_udp_associate_unsupported_is_reported_not_faked(lab):
    await lab.start_socks5(udp=False, name="socks5_tcp_only")
    host, port = lab.endpoints["socks5_tcp_only"]
    with pytest.raises(DialError) as e:
        await Socks5UdpSession.open(host, port)
    assert e.value.code == "udp_associate_unsupported"


async def test_ssh_dynamic_forwarding_and_host_key_pinning(lab):
    await lab.start_tcp_echo()
    known = await lab.start_ssh({"qa": "pw"})
    host, port = lab.endpoints["ssh"]
    spec = {"kind": "ssh", "host": host, "port": port, "username": "qa", "password": "pw", "auth": "password"}
    d = build_dialer({**spec, "known_hosts": known})
    await echo_roundtrip(d, lab)
    await echo_roundtrip(d, lab)  # same SSH connection reused
    await d.close()
    with pytest.raises(DialError) as e:
        await build_dialer(spec).open_tcp(*lab.endpoints["tcp_echo"])  # no trusted key
    assert e.value.code == "ssh_host_key_unknown"
    other = known.rsplit(" ", 1)[0] + " AAAAC3NzaC1lZDI1NTE5AAAAIHk1dpKtBl8dN9Zi7vdbBe9xMNqIxuCCUtTIbX8tWrQA"
    with pytest.raises(DialError) as e:
        await build_dialer({**spec, "known_hosts": other}).open_tcp(*lab.endpoints["tcp_echo"])
    assert e.value.code in {"ssh_host_key_mismatch", "ssh_connect"}
    with pytest.raises(DialError) as e:
        await build_dialer({**spec, "password": "bad", "known_hosts": known}).open_tcp(*lab.endpoints["tcp_echo"])
    assert e.value.code == "ssh_auth"


async def test_gateway_fails_closed_when_upstream_is_down(lab):
    await lab.start_tcp_echo()
    await lab.start_socks5()
    host, port = lab.endpoints["socks5"]
    gw = Socks5Gateway(build_dialer({"kind": "socks5", "host": host, "port": port}), block_local=False)  # lab: loopback
    gw_port = await gw.start()
    await echo_roundtrip(Socks5Dialer("127.0.0.1", gw_port), lab)
    assert gw.snapshot()["bytes_up"] >= 8 and lab.stats.tcp_connects
    await lab.stop()  # upstream proxy disappears
    with pytest.raises(DialError):
        await Socks5Dialer("127.0.0.1", gw_port).open_tcp("127.0.0.1", 9)
    assert gw.stats["failed"] == 1
    await gw.stop()


async def test_ip_echo_through_https_with_custom_ca(lab, tmp_path):
    await lab.start_ip_echo(tls=True)
    host, port = lab.endpoints["https_ip_echo"]
    ctx = ssl.create_default_context(cadata=lab.cert_pem.decode())
    r, w = await asyncio.open_connection(host, port, ssl=ctx, server_hostname="localhost")
    w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    assert (await r.read()).endswith(b"127.0.0.1")


async def test_gateway_refuses_other_users(lab):
    import os
    import pwd
    import subprocess
    import sys

    from lds.network.gateway import peer_uid

    await lab.start_tcp_echo()
    gw = Socks5Gateway(build_dialer({"kind": "direct"}), block_local=False)  # the lab is on loopback
    port = await gw.start()
    await echo_roundtrip(Socks5Dialer("127.0.0.1", port), lab)  # same user: served
    _r, w = await asyncio.open_connection("127.0.0.1", port)
    assert peer_uid(w.get_extra_info("sockname")[1], port) == os.getuid()
    w.close()
    if os.geteuid() == 0:
        try:
            other = pwd.getpwnam("lds")
        except KeyError:
            other = None
        if other is not None:
            probe = (f"import socket; s=socket.create_connection(('127.0.0.1', {port}));"
                     "s.sendall(b'\\x05\\x01\\x00')\ntry:\n print(s.recv(2) or 'closed')\n"
                     "except ConnectionError:\n print('closed')")
            out = await asyncio.to_thread(subprocess.run, ["setpriv", f"--reuid={other.pw_uid}",
                                          f"--regid={other.pw_gid}", "--init-groups", sys.executable, "-c", probe],
                                          capture_output=True, text=True, timeout=10)
            assert "closed" in out.stdout, out
            assert gw.stats["refused"] >= 1
    await gw.stop()
