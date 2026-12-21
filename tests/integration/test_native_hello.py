"""LDS Chromium's own handshakes (the TLS/HTTP rows): the TLS ClientHello on TCP and the QUIC Initial, as a
site's echo sees them (lds.diagnostics.tls_echo's JA4), recorded for the 158 builds installed on Linux, Windows
and macOS, all equal, and the same from 159 on Linux; the TCP one is real Chrome 157's to 159's on devices (MacBook
Air, Samsung A37, Pixel 9a, the capture page's echo), the QUIC one Chrome 159's on a Pixel 9a. A Brave or Samsung Internet identity leaves out Trust Anchor IDs (0xca34,
emulation.NO_TRUST_ANCHOR_IDS): Brave 158's own JA4. Launched directly against a loopback listener that answers
nothing, so a later build that changes them fails here before a site sees it.

Needs a build installed by native/chromium/build.sh (LDS_NATIVE_CHROME). Runs as a regular user (sandbox)."""

from __future__ import annotations

import shutil
import socket
import subprocess
import tempfile
import threading
import time

import pytest

from lds.diagnostics import tls_echo
from tests.integration.test_native_switches import FEATURES, NATIVE

pytestmark = [pytest.mark.chromium, pytest.mark.skipif(not FEATURES, reason="no LDS Chromium build")]

CHROME = "t13d1517h2_8daaf6152771_cb7bf5808d99"  # Chrome 157 to 159 on real devices, LDS 158 on 3 OSes, 159
BRAVE_158 = "t13d1516h2_8daaf6152771_806a8c22fdea"  # Brave 158 on a Mac (no 0xca34)
QUIC = "q13d0312h3_55b375c5d22e_178839b6cec1"  # Chrome 159 on a Pixel 9a, LDS 158 on 3 OSes, 159


def hellos(*args: str) -> tuple[str, str]:
    """(TCP JA4, QUIC JA4) of the build's first flight to a loopback name with LDS's launch switches."""
    tcp, udp = socket.create_server(("127.0.0.1", 0)), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    port = tcp.getsockname()[1]
    udp.bind(("127.0.0.1", port))
    got: dict[str, bytes | list[bytes]] = {}

    def read_tcp() -> None:
        tcp.settimeout(30)
        conn, _ = tcp.accept()
        data = b""
        while len(data) < 5 or len(data) < 5 + int.from_bytes(data[3:5], "big"):
            data += conn.recv(65536) or b"!"
        got["tls"] = data
        conn.close()

    def read_udp() -> None:
        udp.settimeout(30)
        datagrams = [udp.recvfrom(65535)[0]]
        udp.settimeout(1)
        while len(datagrams) < 8:
            try:
                datagrams.append(udp.recvfrom(65535)[0])
            except OSError:
                break
        got["quic"] = datagrams

    for reader, extra in ((read_tcp, []), (read_udp, [f"--origin-to-force-quic-on=hello.test:{port}"])):
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        profile = tempfile.mkdtemp(prefix="lds-hello-")
        proc = subprocess.Popen([str(NATIVE), "--headless=new", f"--user-data-dir={profile}", "--no-first-run",
                                 "--disable-field-trial-config", "--host-resolver-rules=MAP hello.test 127.0.0.1",
                                 *args, *extra, f"https://hello.test:{port}/"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)  # fmt: skip
        t.join(35)
        proc.kill()
        proc.wait(10)
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)
    tcp.close()
    udp.close()
    quic = tls_echo.QuicHellos()
    for d in got.get("quic") or []:
        quic.datagram(d)
    fp = next(iter(quic.fingerprints.values()), {})
    return tls_echo.ja4(tls_echo.parse_client_hello(got["tls"])), fp.get("ja4", "")  # type: ignore[arg-type]


def test_the_builds_tls_and_quic_hellos_are_chromes():
    tcp, quic = hellos()
    assert (tcp, quic) == (CHROME, QUIC)


def test_a_brave_identity_sends_brave_158s_hello():
    tcp, _quic = hellos("--disable-features=TLSTrustAnchorIDs")  # emulation.chromium_flags for Brave
    assert tcp == BRAVE_158
