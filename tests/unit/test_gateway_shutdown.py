"""Gateway shutdown: 'Task was destroyed but it is pending!' and then
'cannot reuse already awaited coroutine' at asyncio.run() shutdown.

Cause: the loop keeps only weak references to tasks. relay()'s two pipe tasks and the handler awaiting them were
held by nothing but each other and the futures they waited on, so once no transport held those futures the garbage
collector finalized them while pending (closing their coroutines); a finalizer that resurrects the cycle (Python
3.14's StreamWriter.__del__ closes its transport through call_soon) leaves the closed task in all_tasks(), and the
shutdown's cancel steps a finished coroutine. The fix keeps running pipes referenced and ends them on cancel."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import weakref
from typing import Any

import pytest

from lds.network.gateway import Socks5Gateway
from lds.network.proxies.dialers import DirectDialer, relay

BAD = ("destroyed but it is pending", "cannot reuse already awaited coroutine", "Unhandled exception")


class _Writer:
    """A stream writer whose transport is gone: nothing but the relay references it or the reader it feeds."""

    task: Any = None

    def __init__(self) -> None:
        self.closed = False

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def write_eof(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _Closing(_Writer):
    """As Python 3.14's StreamWriter: collected unclosed, it closes its transport through call_soon (resurrecting the
    cycle the collector just finalized), and its protocol holds the handler task (StreamReaderProtocol._task)."""

    def __del__(self) -> None:
        asyncio.get_running_loop().call_soon(self.close)


def gw_mod_pipes() -> set[Any]:
    """relay()'s running pipe tasks."""
    from lds.network.proxies import dialers

    return set(getattr(dialers, "_PIPES", ()))


def _run(main: Any) -> list[str]:
    """Run `main` in a new loop as asyncio.run does; the messages of the loop's exception handler, shutdown included."""
    seen: list[str] = []

    async def wrapped() -> None:
        asyncio.get_running_loop().set_exception_handler(
            lambda _loop, ctx: seen.append(f"{ctx.get('message')}: {ctx.get('exception')!r}")
        )
        await main()

    asyncio.run(wrapped())
    return seen


@pytest.mark.parametrize("writer", [_Writer, _Closing], ids=["plain", "resurrecting"])
def test_unreferenced_relay_is_not_collected_while_pending(writer: type[_Writer]) -> None:
    """Both pipes wait on readers that only the relay holds (their transports left the selector): the garbage
    collector must not finalize them; the relay ends when its readers do. Without the fix: 'Task was destroyed but it
    is pending!', and with the resurrecting writer 'cannot reuse already awaited coroutine' at shutdown, as logged."""
    refs: dict[str, Any] = {}

    async def main() -> None:
        r1, r2 = asyncio.StreamReader(), asyncio.StreamReader()
        refs["r"] = (weakref.ref(r1), weakref.ref(r2))
        w1 = writer()
        w1.task = asyncio.get_running_loop().create_task(relay(r1, w1, r2, writer()))  # held only by its writer
        del r1, r2, w1
        for _ in range(3):  # the relay starts its pipes, and both then wait in read()
            await asyncio.sleep(0)
        gc.collect()
        await asyncio.sleep(0)
        readers = [ref() for ref in refs["r"]]
        assert all(readers), "the relay's readers were collected while it ran"
        for r in readers:
            assert r is not None
            r.feed_eof()
        del readers
        for _ in range(5):
            await asyncio.sleep(0)
        assert not gw_mod_pipes(), "pipes still referenced after the relay ended"

    seen = _run(main)
    assert not [m for m in seen if any(b in m for b in BAD)], seen


async def _echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while data := await r.read(1024):
            w.write(data)
            await w.drain()
    except ConnectionError:
        pass
    finally:
        w.close()


async def _relayed(port: int, target: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(b"\x05\x01\x00")
    await w.drain()
    assert await r.readexactly(2) == b"\x05\x00"
    w.write(b"\x05\x01\x00\x01\x7f\x00\x00\x01" + target.to_bytes(2, "big"))
    await w.drain()
    assert (await r.readexactly(10))[1] == 0
    w.write(b"ping")
    await w.drain()
    assert await r.readexactly(4) == b"ping"
    return r, w


@pytest.mark.parametrize("stop", [True, False], ids=["stopped", "left-running"])
def test_leaving_asyncio_run_with_open_relays_logs_nothing(stop: bool, caplog: pytest.LogCaptureFixture) -> None:
    """Relayed connections still open when the script leaves asyncio.run(), with and without gateway.stop()."""

    async def main() -> None:
        echo = await asyncio.start_server(_echo, "127.0.0.1", 0)
        gateway = Socks5Gateway(DirectDialer(), block_local=False)
        port = await gateway.start()
        conns = [await _relayed(port, echo.sockets[0].getsockname()[1]) for _ in range(3)]
        gc.collect()
        if stop:
            await gateway.stop()
            assert not gateway._open and not gw_mod_pipes()
            for r, _ in conns:  # the gateway cut them
                with contextlib.suppress(ConnectionError):
                    assert await asyncio.wait_for(r.read(), 5) == b""
        echo.close()

    with caplog.at_level(logging.DEBUG):
        seen = _run(main)
    logged = [r.getMessage() for r in caplog.records]
    assert not [m for m in [*seen, *logged] if any(b in m for b in BAD)], (seen, logged)


def test_stop_ends_relays_whose_upstream_never_closes() -> None:
    """stop() cancels and awaits every handler and both pipes of each relay, then closes the dialer."""

    async def main() -> None:
        hold = asyncio.Event()

        async def silent(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            await hold.wait()  # a long poll: the upstream never answers or closes

        up = await asyncio.start_server(silent, "127.0.0.1", 0)
        gateway = Socks5Gateway(DirectDialer(), block_local=False)
        port = await gateway.start()
        target = up.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"\x05\x01\x00")
        await w.drain()
        await r.readexactly(2)
        w.write(b"\x05\x01\x00\x01\x7f\x00\x00\x01" + target.to_bytes(2, "big"))
        await w.drain()
        await r.readexactly(10)
        await asyncio.wait_for(gateway.stop(), 10)
        others = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
        assert not [t for t in others if "pipe" in repr(t) or "_handle" in repr(t)], others
        assert not gateway._open and not gw_mod_pipes()
        hold.set()
        up.close()
        w.close()

    seen = _run(main)
    assert not [m for m in seen if any(b in m for b in BAD)], seen
