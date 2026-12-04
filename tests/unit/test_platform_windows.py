"""lds.platform.windows: the owner of a loopback socket, for the TLS proxy's, the gateway's and the UDP relay's check
that only this user's processes use them (Linux reads /proc/net)."""

import os
import socket
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Win32 API")


def test_a_loopback_peer_and_a_udp_socket_are_this_users():
    from lds.network.gateway import peer_is_this_user, udp_port_is_this_user
    from lds.platform import windows

    with socket.create_server(("127.0.0.1", 0)) as srv, socket.create_connection(srv.getsockname()) as cli:
        port, peer = srv.getsockname()[1], cli.getsockname()[1]
        conn, _ = srv.accept()
        with conn:
            assert windows.tcp_peer_pid(peer, port) == os.getpid() and peer_is_this_user(peer, port)
            assert not peer_is_this_user(port, peer + 1)  # no such connection
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", 0))
        assert udp_port_is_this_user(udp.getsockname()[1])
    assert windows.pid_is_this_user(os.getpid()) and not windows.pid_is_this_user(4)  # the System process: SYSTEM's


def test_who_may_change_a_directory_and_a_private_one(tmp_path):
    """C:\\ lets other users change what is created under it (Users or Authenticated Users, by the Windows edition); a
    private directory (an LDS build's, the run directory) has its own ACL: this user, SYSTEM and Administrators only."""
    from lds.core.paths import ensure_private_dir
    from lds.platform import windows

    shared = os.path.join(os.environ.get("SYSTEMDRIVE", "C:") + "\\", f"lds-acl-test-{os.getpid()}")
    os.mkdir(shared)
    try:
        assert "may change it" in (windows.others_may_write(shared) or "")
        private = ensure_private_dir(tmp_path.parent / f"{tmp_path.name}-p" / "x")
        assert windows.others_may_open(str(private)) is None and windows.others_may_write(str(private)) is None
        (private / "f").write_text("x")
        assert windows.others_may_open(str(private / "f")) is None  # what it holds inherits the private ACL
        os.rename(private, os.path.join(shared, "moved"))  # a move keeps the ACL of its own
        assert windows.others_may_write(os.path.join(shared, "moved")) is None
    finally:
        import shutil

        shutil.rmtree(shared)
    assert "cannot be read" in windows.others_may_write(shared)


def test_the_cpu_flags_are_cpuid_s():
    """This host's instruction sets as /proc/cpuinfo names them (the raster, libm and audio arch checks)."""
    from lds.platform import windows
    from lds.runtime.browser import emulation

    flags = windows.cpu_flags()
    assert "sse4_1" in flags  # every x86-64 CPU Windows 11 runs on
    assert ("avx2" in flags) <= ("avx" in flags) and ("avx512vl" in flags) <= ("avx512f" in flags)
    assert emulation.host_cpu_flags() == flags


def test_an_ssh_session_has_no_interactive_desktop():
    """The build server's tests run over SSH: a window station that is not WinSta0, as a service's."""
    from lds.platform import windows

    assert windows.interactive_desktop() == (os.environ.get("SSH_CONNECTION") is None)


def test_this_process_is_listed_in_its_own_session_as_this_users():
    """WTS's sessions and processes (lds.platform.desktop.pick_windows): this process is this user's, in a session
    Windows lists; a private window station may be created (no desktop: Chromium headed there, not headless)."""
    from lds.platform import windows

    sessions, procs = windows.sessions()
    here = [(s, mine) for s, pid, _name, mine in procs if pid == os.getpid()]
    assert here and here[0][1] and here[0][0] in {s for s, _state in sessions}
    assert not any(mine for _s, pid, _name, mine in procs if pid == 4)  # the System process: SYSTEM's
    assert windows.private_desktop_screen()  # this session's display: 1024x768 for a service or an SSH login
