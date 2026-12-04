"""This user's desktop session (lds.platform.desktop) without a desktop: how each OS's session is found (mocked),
which display a session's browser gets (BrowserRuntimeManager.display_mode), the Linux launch with the session's
display variables, and the relay's protocol run locally (POSIX) as it runs in a desktop session."""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

import lds.platform
from lds.platform import desktop, macos
from lds.platform.linux import desktop as linux_desktop
from lds.runtime.browser import manager as manager_mod
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.network.test_network_protections import fake_build

OWN, OTHER = True, False


def test_windows_takes_this_users_logged_on_session_with_a_shell():
    """Active first, then disconnected (the user's RDP session: its windows show when it reconnects); another user's
    Explorer, a session without one (services, a RemoteApp login) or one still connecting never."""
    sessions = [(0, desktop.WTS_DISCONNECTED), (1, desktop.WTS_DISCONNECTED), (2, desktop.WTS_ACTIVE), (3, 1)]
    procs = [(0, 900, "svchost.exe", OWN), (1, 6484, "explorer.exe", OWN), (2, 7000, "explorer.exe", OTHER),
             (3, 7100, "EXPLORER.EXE", OWN)]  # fmt: skip
    assert desktop.pick_windows(sessions, procs) == "1"  # 2 is another user's, 3 is only connecting
    assert desktop.pick_windows([*sessions, (4, desktop.WTS_ACTIVE)], [*procs, (4, 1, "explorer.exe", OWN)]) == "4"
    assert desktop.pick_windows(sessions, [p for p in procs if p[1] != 6484]) is None
    assert desktop.pick_windows([], []) is None


def test_linux_takes_a_graphical_session_and_its_display_variables(monkeypatch):
    """loginctl's sessions of this uid only: an X11 or Wayland one (a tty or SSH login is none), active first; the
    leader's environment when it is this user's, else the user's systemd manager's, else loginctl's Display."""
    tty = {"Id": "3", "Type": "tty", "Class": "user", "State": "active"}
    greeter = {"Id": "c1", "Type": "wayland", "Class": "greeter", "State": "online"}
    gnome = {"Id": "2", "Type": "wayland", "Class": "user", "State": "online", "Leader": "1234"}
    assert desktop.pick_linux([tty, greeter, gnome]) == gnome
    assert desktop.pick_linux([gnome, {**gnome, "Id": "5", "State": "active"}])["Id"] == "5"
    assert desktop.pick_linux([tty, greeter, {**gnome, "State": "closing"}]) is None
    leader = {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000", "HOME": "/home/u", "SECRET": "x"}
    assert desktop.linux_env([leader], gnome, 1000) == {"WAYLAND_DISPLAY": "wayland-0",
                                                        "XDG_RUNTIME_DIR": "/run/user/1000"}  # fmt: skip
    assert desktop.linux_env([{}, {"DISPLAY": ":1"}], gnome, 1000) == {"DISPLAY": ":1",
                                                                       "XDG_RUNTIME_DIR": "/run/user/1000"}  # fmt: skip
    assert desktop.linux_env([{}], {"Display": ":0"}, 7)["DISPLAY"] == ":0"
    assert desktop.linux_env([{"XDG_RUNTIME_DIR": "/run/user/7"}], {}, 7) == {}  # no display named: none

    calls = []

    def run(argv, **kw):
        calls.append(argv)
        out = {"show-user": "Sessions=3 2\n", "show-session": "Type=x11\nClass=user\nState=active\nLeader=1\n"
               "Display=:5\n" if argv[2] == "2" else "Type=tty\nClass=user\nState=online\n",
               "--user": "DISPLAY=:5\nXAUTHORITY=/run/user/1000/gdm/Xauthority\n"}  # fmt: skip
        return SimpleNamespace(stdout=out.get(argv[1], ""), returncode=0)

    monkeypatch.setattr(linux_desktop.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(linux_desktop.subprocess, "run", run)
    monkeypatch.setattr(linux_desktop.os, "getuid", lambda: 1000, raising=False)
    got = linux_desktop.session()  # /proc/1/environ is root's: unreadable, the systemd manager's then
    assert got == desktop.Desktop("2", {"DISPLAY": ":5", "XAUTHORITY": "/run/user/1000/gdm/Xauthority",
                                        "XDG_RUNTIME_DIR": "/run/user/1000"})  # fmt: skip
    assert calls[0] == ["loginctl", "show-user", "1000", "-p", "Sessions"]  # never another uid's sessions


def test_macos_takes_this_users_gui_domain_and_starts_a_job_there(monkeypatch, tmp_path):
    """launchd's gui/<uid> exists only with an Aqua login; a job bootstrapped there runs in it, abandons its process
    group (the relay's children run on) and is booted out by the cleanup."""
    runs = []

    def run(argv, **kw):
        runs.append(argv)
        if argv[1] == "bootstrap":
            import plistlib

            runs.append(plistlib.loads(Path(argv[3]).read_bytes()))
        return SimpleNamespace(returncode=0 if logged_in else 113, stderr=b"Bad request.")

    monkeypatch.setattr(macos.subprocess, "run", run)
    monkeypatch.setattr(macos.os, "getuid", lambda: 501, raising=False)
    logged_in = False
    assert macos.gui_domain() is None
    logged_in = True
    assert macos.gui_domain() == "gui/501" and runs[-1] == ["launchctl", "print", "gui/501"]
    unload = macos.start_in_session("gui/501", ["/py", "-m", "lds.platform.desktop", "/r", "t"], "/b", tmp_path)
    job = runs[-1]
    assert runs[-2][:3] == ["launchctl", "bootstrap", "gui/501"] and not list(tmp_path.iterdir())  # plist gone
    assert job["ProgramArguments"][2] == "lds.platform.desktop" and job["AbandonProcessGroup"] and job["RunAtLoad"]
    unload()
    assert runs[-1] == ["launchctl", "bootout", f"gui/501/{job['Label']}"]
    logged_in = False
    with pytest.raises(OSError, match="Bad request"):
        macos.start_in_session("gui/501", ["/py"], "/b", tmp_path)


def test_the_display_mode(monkeypatch):
    """The profile's headless wins; this process' display; this user's desktop session; Xvfb; on Windows a window
    station of the run's own when the profile's window fits its screen (Windows clamps a larger window: a 1920x1040
    window came out 1044x788 on a service's 1024x768); else headless. Settings.desktop_session off: today's modes."""

    def env(**e):
        return BrowserEnvironmentConfig.model_validate(e)

    desk, auto, headed, headless = desktop.Desktop("1"), env(), env(headless=False), env(headless=True)
    monkeypatch.setattr(manager_mod.sys, "platform", "linux")  # no window station of its own first
    monkeypatch.setattr(manager_mod, "display_available", lambda: False)
    monkeypatch.setattr(desktop, "find", lambda: desk)
    monkeypatch.setattr(manager_mod, "xvfb_path", lambda: "/usr/bin/Xvfb")
    mode = manager_mod.display_mode
    assert mode(True, headless) == ("headless", None) and mode(True, auto) == mode(True) == ("desktop", desk)
    assert mode(True, headed) == ("desktop", desk) and mode(False, auto) == ("xvfb", None)
    monkeypatch.setattr(manager_mod, "display_available", lambda: True)
    assert mode(True, auto) == ("display", None)
    monkeypatch.setattr(manager_mod, "display_available", lambda: False)
    monkeypatch.setattr(desktop, "find", lambda: None)
    monkeypatch.setattr(manager_mod, "xvfb_path", lambda: None)
    assert mode(True, auto) == ("headless", None) and mode(True, headed) == ("display", None)  # no_display, as before
    station = SimpleNamespace(private_desktop_screen=lambda: (1024, 768))
    small = env(window={"x": 24, "y": 18, "width": 1000, "height": 750})
    big = env(screen={"width": 1920, "height": 1080}, window={"x": 0, "y": 0, "width": 1920, "height": 1040})
    retina = env(screen={"width": 800, "height": 600}, device_scale_factor=2)  # 1600x1200 px
    monkeypatch.setitem(sys.modules, "lds.platform.windows", station)
    monkeypatch.setattr(lds.platform, "windows", station, raising=False)
    monkeypatch.setattr(manager_mod.sys, "platform", "win32")
    try:
        got = [mode(True, e)[0] for e in (auto, headed, small, big, retina, headless)] + [mode(False, auto)[0]]
    finally:
        monkeypatch.undo()
    assert got == ["private", "private", "private", "headless", "headless", "headless", "headless"]


async def test_a_linux_desktop_session_gets_the_window_and_its_display(api, container, tmp_path, monkeypatch):
    """No display of its own, this user's X11 login found: the browser is headed with the session's variables, no
    Xvfb, the spec says where (the live view's Mode), and validation warns of no fallback."""
    build = await fake_build(container, tmp_path)
    container.settings.desktop_session = True
    monkeypatch.setattr(manager_mod, "display_available", lambda: False)
    monkeypatch.setattr(manager_mod, "xvfb_path", lambda: "/usr/bin/Xvfb")
    seat = {"DISPLAY": ":77", "XAUTHORITY": "/run/user/1000/gdm/Xauthority", "XDG_RUNTIME_DIR": "/run/user/1000"}
    monkeypatch.setattr(desktop, "find", lambda: desktop.Desktop("2", seat))
    p = (await api.post("/profiles", json={"name": "d", "browser_build_id": build, "environment": {}})).json()
    assert not {"virtual_display", "headless_fallback", "no_display"} & {i["code"] for i in p["validation"]["issues"]}
    spec = (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0]
    assert (spec.display_mode, spec.desktop, spec.headless, spec.display) == ("desktop", "2", False, None)
    assert {k: spec.env[k] for k in seat} == seat
    assert "--disable-backgrounding-occluded-windows" in spec.args  # covered by a person's windows, it renders on
    container.settings.desktop_session = False  # the tests' default: today's Xvfb
    spec = (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0]
    assert spec.display_mode == "xvfb" and spec.desktop is None and spec.env.get("DISPLAY") != ":77"
    assert "--disable-backgrounding-occluded-windows" not in spec.args


async def test_the_relay_spawns_and_pipes(monkeypatch, tmp_path):
    """The relay as Task Scheduler or launchd starts it, here a local process: it proves the token, then starts the
    command detached (its pid, its output in the log, alive after the relay) or carries its stdin and stdout; the
    cleanup runs once the relay has ended."""
    cleaned = []

    def start(session, argv, workdir):
        assert session == "s" and argv[1:3] == ["-m", "lds.platform.desktop"]
        subprocess.Popen(argv, cwd=desktop.BACKEND)
        return lambda: cleaned.append(session)

    monkeypatch.setattr(desktop, "_start", start)
    log = tmp_path / "host.log"
    child = "import sys, time; print('host up', flush=True); time.sleep(30)"
    pid = await desktop.spawn("s", [sys.executable, "-c", child], dict(os.environ), str(tmp_path), log)
    try:
        assert psutil.Process(pid).cmdline()[-1] == child and cleaned == ["s"]
        for _ in range(50):
            if log.read_text().strip() == "host up":
                break
            await asyncio.sleep(0.1)
        assert log.read_text().strip() == "host up"
    finally:
        psutil.Process(pid).kill()
    echo = "import sys\nfor line in sys.stdin: print(line.strip().upper(), flush=True)"
    proc = await desktop.open_pipes("s", [sys.executable, "-c", echo], dict(os.environ))
    proc.stdin.write(b"hello\n")
    await proc.stdin.drain()
    assert (await asyncio.wait_for(proc.stdout.readline(), 10)).strip() == b"HELLO" and proc.returncode is None
    proc.stdin.write_eof()  # end of input: the process ends, the relay closes the connection
    assert await asyncio.wait_for(proc.wait(), 10) == 0 and cleaned == ["s", "s"]
    for _ in range(50):
        if not psutil.pid_exists(proc.pid):
            break
        time.sleep(0.1)
    assert not psutil.pid_exists(proc.pid)


async def test_a_relay_with_the_wrong_token_is_refused(monkeypatch):
    """Whatever connects without the start's one-time token gets nothing; the start fails when the relay never
    comes (here: the cleanup still runs)."""
    cleaned = []

    def start(session, argv, workdir):
        address = argv[3]
        subprocess.Popen([sys.executable, "-m", "lds.platform.desktop", address, "not-the-token"], cwd=desktop.BACKEND)
        return lambda: cleaned.append(1)

    monkeypatch.setattr(desktop, "_start", start)
    monkeypatch.setattr(desktop.asyncio, "wait_for", _short(desktop.asyncio.wait_for))
    with pytest.raises(TimeoutError):
        await desktop.spawn("s", [sys.executable, "-c", "pass"], {}, "/", Path("/dev/null"))
    assert cleaned == [1]


def _short(wait_for):
    async def short(aw, timeout):
        return await wait_for(aw, min(timeout, 3))

    return short
