"""This user's own graphical desktop session, and a session's browser started in it (a physical window there).

LDS often runs outside the desktop it could show a window on: started over SSH or as a service while the same user
is logged in graphically (an RDP or console login on Windows, an Aqua login on macOS, an X11 or Wayland login on
Linux). find() names that session, never another user's; the browser then runs there as a real window while LDS keeps
its control channel and its live view.

Windows and macOS start no process in another session directly: a one-shot job of the session (an on-demand Task
Scheduler task with the user's interactive token, a job in launchd's gui/<uid> domain) starts this module's relay
there (`python -m lds.platform.desktop ADDRESS TOKEN`). It connects back (a unix socket in a private directory, or a
loopback port only this user's processes may use), proves the one-time token, takes the command, environment and
working directory, starts the command and either reports its pid and exits (spawn: the runtime host, which talks to
LDS over its control socket and outlives the server) or carries its stdin and stdout (pipes: the WebKit runner, whose
protocol they are). Linux needs no relay: the session's display variables (env) are enough."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
BACKEND = str(Path(__file__).resolve().parents[2])  # the relay's working directory: `-m` imports this copy of LDS
WTS_ACTIVE, WTS_DISCONNECTED = 0, 4  # WTS_CONNECTSTATE_CLASS: logged on, connected or not (its windows show later)
DISPLAY_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
# Windows: the relay's children (and the server's runtime hosts) get a console of their own that is never shown (no
# window flashes on the desktop), in a process group of their own (the server's Ctrl+C is not theirs)
NO_WINDOW = 0x08000000 | 0x200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


@dataclass(frozen=True)
class Desktop:
    session: str  # Windows' session id, macOS' launchd domain (gui/<uid>), Linux's login session
    env: dict[str, str] = field(default_factory=dict)  # Linux: the session's display variables (DISPLAY_VARS)

    @property
    def relayed(self) -> bool:
        """Whether a process gets there through the relay (Windows, macOS); Linux's takes the session's env."""
        return not self.env


def find() -> Desktop | None:
    """This user's graphical login session, or None (none, or another user's only). Callers ask only when this
    process has no display of its own (lds.runtime.browser.manager.display_available)."""
    try:
        if WINDOWS:
            from lds.platform import windows

            session = pick_windows(*windows.sessions())
            return Desktop(session) if session else None
        if MAC:
            from lds.platform import macos

            domain = macos.gui_domain()
            return Desktop(domain) if domain else None
        if sys.platform.startswith("linux"):
            from lds.platform.linux import desktop

            return desktop.session()
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def pick_windows(sessions: list[tuple[int, int]], processes: list[tuple[int, int, str, bool]]) -> str | None:
    """The Windows session for a window (windows.sessions' lists): one of this user's with an Explorer shell (a
    desktop, not a RemoteApp's or a service's), logged on: an active one first, then a disconnected one."""
    shells = {s for s, _pid, name, mine in processes if mine and name.lower() == "explorer.exe"}
    for state in (WTS_ACTIVE, WTS_DISCONNECTED):
        for sid, st in sessions:
            if st == state and sid in shells:
                return str(sid)
    return None


def pick_linux(sessions: list[dict[str, str]]) -> dict[str, str] | None:
    """This user's graphical login among loginctl's sessions (show-session properties): an X11 or Wayland session of
    class user, an active one first, then one that is online (logged in, not in front)."""
    graphical = [s for s in sessions if s.get("Type") in ("x11", "wayland") and s.get("Class", "user") == "user"]
    for state in ("active", "online"):
        for s in graphical:
            if s.get("State") == state:
                return s
    return None


def linux_env(environs: list[dict[str, str]], props: dict[str, str], uid: int) -> dict[str, str]:
    """The session's display variables: those of the first environment that names a display (its leader's, then the
    user's systemd manager's, which desktops import theirs into), else loginctl's Display; {} without a display."""
    env = next(({k: e[k] for k in DISPLAY_VARS if e.get(k)} for e in environs
                if e.get("DISPLAY") or e.get("WAYLAND_DISPLAY")), {})  # fmt: skip
    if not env and props.get("Display"):
        env["DISPLAY"] = props["Display"]
    if env:
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    return env


# ---- the relay: LDS's side ----------------------------------------------------------------------------------------

Cleanup = Callable[[], None]
_LIMIT = 64 * 1024 * 1024  # a line of the WebKit runner's protocol (a frame), as lds.runtime.webkit.Live reads it


async def _relay(session: str, job: dict[str, Any]) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int, Cleanup]:
    """Start the relay in `session` and hand it `job`: its connection, the started process' pid and the cleanup of
    what started the relay (Task Scheduler's task, launchd's job), for once the relay has ended."""
    token = secrets.token_hex(16)
    joined: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = (
        asyncio.get_running_loop().create_future()
    )

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if WINDOWS:  # a loopback port: only a process of this user may be the relay
                from lds.network.gateway import peer_is_this_user

                peer, own = writer.get_extra_info("peername")[1], writer.get_extra_info("sockname")[1]
                if not await asyncio.to_thread(peer_is_this_user, peer, own):
                    raise ValueError("not this user's process")
            hello = json.loads(await asyncio.wait_for(reader.readline(), 10) or b"{}")
            if joined.done() or not secrets.compare_digest(str(hello.get("token", "")), token):
                raise ValueError("not the relay")
            joined.set_result((reader, writer))
        except (OSError, ValueError, TimeoutError):
            writer.close()

    workdir = Path(tempfile.mkdtemp(prefix="lds-d-"))  # private (0700; Windows: the user's own temporary directory)
    cleanup: Cleanup = _nothing
    try:
        if WINDOWS:
            server = await asyncio.start_server(accept, "127.0.0.1", 0, limit=_LIMIT)
            address = f"tcp:{server.sockets[0].getsockname()[1]}"
        else:
            server = await asyncio.start_unix_server(accept, str(workdir / "r"), limit=_LIMIT)
            address = str(workdir / "r")
        python = Path(sys.executable)
        if WINDOWS and python.with_name("pythonw.exe").exists():  # no console window on the desktop for the relay
            python = python.with_name("pythonw.exe")
        try:
            cleanup = await asyncio.to_thread(_start, session, [str(python), "-m", __name__, address, token], workdir)
            reader, writer = await asyncio.wait_for(joined, 60)
        finally:
            server.close()
        if WINDOWS:  # a deleted task's running instance runs on: no task is left behind should this server die
            await asyncio.to_thread(cleanup)
            cleanup = _nothing
        writer.write(json.dumps(job).encode() + b"\n")
        await writer.drain()
        answer = json.loads(await asyncio.wait_for(reader.readline(), 30) or b"{}")
        if not answer.get("pid"):
            writer.close()
            raise OSError(f"the desktop session did not start it: {answer.get('error') or 'no answer'}")
    except BaseException:
        await asyncio.to_thread(cleanup)
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return reader, writer, int(answer["pid"]), cleanup


def _nothing() -> None:
    pass


def _start(session: str, argv: list[str], workdir: Path) -> Cleanup:
    """Start `argv` (the relay) in `session`; the cleanup of what that left (the task, the launchd job)."""
    if WINDOWS:
        from lds.platform import windows

        return windows.start_in_session(argv, BACKEND, workdir)
    from lds.platform import macos

    return macos.start_in_session(session, argv, BACKEND, workdir)


async def spawn(session: str, argv: list[str], env: dict[str, str], cwd: str, log: Path) -> int:
    """Start `argv` detached in the desktop `session` (stdout and stderr appended to `log`); its pid."""
    _reader, writer, pid, cleanup = await _relay(session, {"argv": argv, "env": env, "cwd": cwd, "log": str(log)})
    writer.close()
    await asyncio.to_thread(cleanup)  # the relay has ended or is ending; the process runs on by itself
    return pid


class RelayedProcess:
    """A process the relay started in a desktop session, as asyncio's Process for lds.runtime.webkit.Live: its stdin
    and stdout are the relay's connection; it is no child of this process, so it is waited for by its pid."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, pid: int, cleanup: Cleanup) -> None:
        self.stdout, self.stdin, self.pid, self._cleanup = reader, writer, pid, cleanup
        self.returncode: int | None = None
        self._ended: asyncio.Future[int] | None = None
        try:
            self._proc: psutil.Process | None = psutil.Process(pid)  # its start time: never a later process' pid
        except psutil.Error:
            self._proc = None

    async def wait(self) -> int:
        if self._ended is None:
            self._ended = asyncio.ensure_future(self._end())
        return await asyncio.shield(self._ended)

    async def _end(self) -> int:
        code = None
        if self._proc is not None:
            with contextlib.suppress(psutil.Error):
                code = await asyncio.to_thread(self._proc.wait)  # Windows: its exit code; POSIX: None (no child)
        self.returncode = code if isinstance(code, int) else 0
        self.stdin.close()
        await asyncio.to_thread(self._cleanup)
        return self.returncode

    def kill(self) -> None:
        if self._proc is not None:
            with contextlib.suppress(psutil.Error):
                self._proc.kill()  # Windows: the runner's job object ends what it started
        self.stdin.close()


async def open_pipes(session: str, argv: list[str], env: dict[str, str], cwd: str | None = None) -> RelayedProcess:
    """Start `argv` in the desktop `session` with its stdin and stdout through the relay (stderr discarded)."""
    return RelayedProcess(*await _relay(session, {"argv": argv, "env": env, "cwd": cwd}))


# ---- the relay: in the desktop session ----------------------------------------------------------------------------


def _connect(address: str) -> socket.socket:
    if address.startswith("tcp:"):
        return socket.create_connection(("127.0.0.1", int(address[4:])), timeout=30)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(30)
    s.connect(address)
    return s


def _pump(src: Any, dst: Any) -> None:
    """Copy until either side ends; then end `dst`'s input (a socket's writing half, a pipe)."""
    with contextlib.suppress(OSError, ValueError):
        while data := src.read1(65536):
            if isinstance(dst, socket.socket):
                dst.sendall(data)
            else:
                dst.write(data)
                dst.flush()
    with contextlib.suppress(OSError, ValueError):
        if isinstance(dst, socket.socket):
            dst.shutdown(socket.SHUT_WR)
        else:
            dst.close()


def _feed(src: Any, proc: subprocess.Popen[bytes]) -> None:
    """LDS's input to the process; once LDS closes the connection its input ends, and it is ended if it runs on."""
    _pump(src, proc.stdin)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def main(argv: list[str] | None = None) -> int:
    address, token = (argv or sys.argv[1:])[:2]
    conn = _connect(address)
    conn.sendall(json.dumps({"token": token}).encode() + b"\n")
    rfile = conn.makefile("rb")
    job = json.loads(rfile.readline() or b"{}")
    conn.settimeout(None)
    flags: dict[str, Any] = {"creationflags": NO_WINDOW} if WINDOWS else {"start_new_session": True}
    where = {"env": job.get("env"), "cwd": job.get("cwd") or None, **flags}
    try:
        if log := job.get("log"):  # spawn: it runs on by itself, its output in the log
            with open(log, "ab") as out:
                proc = subprocess.Popen(job["argv"], stdin=subprocess.DEVNULL, stdout=out, stderr=out, **where)
        else:
            proc = subprocess.Popen(job["argv"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, **where)  # fmt: skip
    except (OSError, KeyError, TypeError, ValueError) as e:
        conn.sendall(json.dumps({"error": f"{type(e).__name__}: {e}"}).encode() + b"\n")
        return 1
    conn.sendall(json.dumps({"pid": proc.pid}).encode() + b"\n")
    if log:
        conn.close()
        return 0
    threading.Thread(target=_feed, args=(rfile, proc), daemon=True).start()
    _pump(proc.stdout, conn)  # its output to LDS, until it ends
    code = proc.wait()
    conn.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
