"""lds.platform.proactor: a transport whose socket's shutdown() fails (a peer's reset, Windows' proactor loop) still
closes its socket and leaves its server, so the server's wait_closed() returns (a test server's teardown hung for 6
hours on Windows: CPython skipped both)."""

import sys

from lds.platform.proactor import call_connection_lost


class _Sock:
    closed = False

    def fileno(self) -> int:
        return -1 if self.closed else 7

    def shutdown(self, how: int) -> None:
        raise ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")

    def close(self) -> None:
        self.closed = True


class _Server:
    detached = 0

    def _detach(self, *transport: object) -> None:
        self.detached += 1


class _Transport:
    def __init__(self) -> None:
        self._called_connection_lost = False
        self._sock, self._server, self._protocol, self.lost = _Sock(), _Server(), self, []

    def connection_lost(self, exc: BaseException | None) -> None:
        self.lost.append(exc)


def test_a_reset_connection_closes_its_socket_and_leaves_its_server():
    t = _Transport()
    sock, server = t._sock, t._server
    call_connection_lost(t, None)
    call_connection_lost(t, None)  # once only
    assert t.lost == [None] and sock.closed and server.detached == 1
    assert t._sock is None and t._server is None and t._called_connection_lost
    if sys.platform == "win32":  # every LDS process: lds/__init__.py
        from asyncio import proactor_events

        assert proactor_events._ProactorBasePipeTransport._call_connection_lost is call_connection_lost
