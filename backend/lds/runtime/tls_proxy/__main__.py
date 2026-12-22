"""`python -m lds.runtime.tls_proxy --spec <file>`: a WebKit session's LDS TLS proxy inside the profile's network
namespace (OS isolation, lds.devicelab.tls), started by lds-helper (netns.spawn_runtime) as the LDS user. On a tunnel
its outbound requests leave through the namespace's tunnel and names resolve with the namespace's resolv.conf; on a
proxy or SSH network ("gateway") through a SOCKS5 gateway in the namespace whose dialer reaches the network's proxy on
sockets lds-helper opens (netns.connect), with the namespace's UDP through its tun relay where the proxy relays UDP;
without a network nothing leaves. It serves the connections LDS passes over the spec's unix socket
(lds.runtime.tls_proxy.PassingListener), UDP sockets, names and TCP connections of the namespace on "udp_socket"
(serve_udp_requests), and exits when LDS closes the first. The spec (0600, deleted on read): {"ca_dir", "impersonate",
"socket", "udp_socket", "h3", "gateway": {"spec", "helper_socket", "profile_id", "udp_tun", "dns_servers",
"block_local", "blocklists"}}."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
from pathlib import Path
from typing import Any

from lds.runtime.tls_proxy import TlsProxy, serve_passed, serve_udp_requests


def _gateway(g: dict[str, Any], proxy: TlsProxy) -> None:
    """The namespace's way out on a proxy network, on an event loop of its own thread: the gateway (and the tun relay)
    as lds.runtime.host runs them for Chromium; the proxy dials the gateway."""
    from lds.network import blocklist
    from lds.network.factory import build_dialer
    from lds.network.gateway import Socks5Gateway
    from lds.network.proxies.socks5_udp import Socks5UdpSession
    from lds.network.udp_relay import TunUdpRelay, open_tun
    from lds.platform.linux.helper_client import HelperClient

    loop = asyncio.new_event_loop()
    helper, pid, spec = HelperClient(g["helper_socket"]), g["profile_id"], g["spec"]
    started = threading.Event()

    async def connector(host: str, port: int) -> Any:
        return await helper.connect(pid, host, port)

    async def udp_connector(host: str, port: int) -> Any:
        return await helper.connect(pid, host, port, udp=True)

    async def associate() -> Socks5UdpSession:
        user, password = spec.get("username"), spec.get("password")
        return await Socks5UdpSession.open(spec["host"], spec["port"], user, password, timeout=15,
                                           tcp_connector=connector, udp_connector=udp_connector)  # fmt: skip

    async def start() -> None:
        blocked = blocklist.load([Path(b) for b in g["blocklists"]])
        gateway = Socks5Gateway(
            build_dialer(spec, connector),
            blocked=blocked,
            block_local=bool(g["block_local"]),
            resolvers=g["dns_servers"],
        )  # page names with the network's DNS, through it
        await gateway.start()
        if g.get("udp_tun"):  # the tun relay lets DNS to the network's plain servers through (a DoH URL is TCP)
            TunUdpRelay(open_tun(g["udp_tun"]), associate, block_local=bool(g["block_local"]),
                        resolvers=frozenset(g["dns_servers"])).start()  # fmt: skip
        proxy.upstream, proxy.refuse = f"socks5h://127.0.0.1:{gateway.port}", gateway.refuses
        started.set()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(start())
        loop.run_forever()

    threading.Thread(target=run, name="lds-tls-gateway", daemon=True).start()
    if not started.wait(30):
        raise SystemExit("the namespace's gateway did not start")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m lds.runtime.tls_proxy")
    ap.add_argument("--spec", required=True)
    path = Path(ap.parse_args(argv).spec)
    spec = json.loads(path.read_text(encoding="utf-8"))
    path.unlink(missing_ok=True)
    proxy = TlsProxy(ca_dir=spec["ca_dir"], impersonate=str(spec["impersonate"]))
    proxy.partitioned_cookies = bool(spec.get("partitioned_cookies"))
    proxy.header_order = spec.get("header_order")  # Chrome on iOS's order (profiles.header_order_for)
    proxy.h3 = bool(spec.get("h3"))  # the namespace's own UDP: the tunnel, or the tun relay to the SOCKS5 proxy
    if spec.get("gateway"):
        _gateway(spec["gateway"], proxy)
    if spec.get("udp_socket"):
        serve_udp_requests(spec["udp_socket"], proxy)
    serve_passed(proxy, spec["socket"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
