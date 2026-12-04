"""Windows parts of LDS's platform interfaces, on the Win32 API through ctypes (imported on Windows only).

Who owns a loopback socket: Linux reads it from /proc/net (lds.network.gateway.peer_uid); here the TCP and UDP
tables give the owning process (GetExtendedTcpTable, GetExtendedUdpTable) and its token the user (a SID)."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import os
import socket
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

_iphlpapi = ctypes.WinDLL("iphlpapi")
_advapi32 = ctypes.WinDLL("advapi32")
_kernel32 = ctypes.WinDLL("kernel32")
_table_args = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int,
               wintypes.ULONG)  # fmt: skip
for _get in (_iphlpapi.GetExtendedTcpTable, _iphlpapi.GetExtendedUdpTable):
    _get.argtypes, _get.restype = _table_args, wintypes.DWORD
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
_advapi32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD))  # fmt: skip
_advapi32.GetLengthSid.argtypes, _advapi32.GetLengthSid.restype = (ctypes.c_void_p,), wintypes.DWORD

_TCP_TABLE_OWNER_PID_ALL, _UDP_TABLE_OWNER_PID = 5, 1
_ERROR_INSUFFICIENT_BUFFER = 122
_PROCESS_QUERY_LIMITED_INFORMATION, _TOKEN_QUERY, _TOKEN_USER = 0x1000, 0x0008, 1


class _Tcp4(ctypes.Structure):  # MIB_TCPROW_OWNER_PID
    _fields_ = [("state", wintypes.DWORD), ("local_addr", wintypes.DWORD), ("local_port", wintypes.DWORD),
                ("remote_addr", wintypes.DWORD), ("remote_port", wintypes.DWORD), ("pid", wintypes.DWORD)]  # fmt: skip


class _Tcp6(ctypes.Structure):  # MIB_TCP6ROW_OWNER_PID
    _fields_ = [("local_addr", ctypes.c_ubyte * 16), ("local_scope", wintypes.DWORD), ("local_port", wintypes.DWORD),
                ("remote_addr", ctypes.c_ubyte * 16), ("remote_scope", wintypes.DWORD), ("remote_port", wintypes.DWORD),
                ("state", wintypes.DWORD), ("pid", wintypes.DWORD)]  # fmt: skip


class _Udp4(ctypes.Structure):  # MIB_UDPROW_OWNER_PID
    _fields_ = [("local_addr", wintypes.DWORD), ("local_port", wintypes.DWORD), ("pid", wintypes.DWORD)]


class _Udp6(ctypes.Structure):  # MIB_UDP6ROW_OWNER_PID
    _fields_ = [("local_addr", ctypes.c_ubyte * 16), ("local_scope", wintypes.DWORD), ("local_port", wintypes.DWORD),
                ("pid", wintypes.DWORD)]  # fmt: skip


def _rows(get, family: int, kind: int, row: type[ctypes.Structure]) -> list:
    """The rows of one family's table: a DWORD count, then the rows (4-byte aligned)."""
    size = wintypes.DWORD(0)
    get(None, ctypes.byref(size), False, family, kind, 0)
    for _ in range(5):  # the table may grow between the calls
        buf = ctypes.create_string_buffer(size.value)
        err = get(buf, ctypes.byref(size), False, family, kind, 0)
        if err == 0:
            count = int.from_bytes(buf.raw[:4], "little")
            return list((row * count).from_buffer_copy(buf.raw, 4)) if count else []
        if err != _ERROR_INSUFFICIENT_BUFFER:
            break
    return []


def _port(value: int) -> int:
    return socket.ntohs(value & 0xFFFF)  # network byte order in the low word


def _user_sid(process: int) -> bytes | None:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD(0)
        _advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not size.value or not _advapi32.GetTokenInformation(token, _TOKEN_USER, buf, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER.User.Sid
        return ctypes.string_at(sid, _advapi32.GetLengthSid(sid))
    finally:
        _kernel32.CloseHandle(token)


@functools.cache
def _own_sid() -> bytes | None:
    return _user_sid(_kernel32.GetCurrentProcess())


def pid_is_this_user(pid: int | None) -> bool:
    """Whether process `pid` runs as this process's user. A process this user cannot open (another user's) is not."""
    if not pid:
        return False
    if pid == os.getpid():
        return True
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return False
    try:
        sid = _user_sid(process)
    finally:
        _kernel32.CloseHandle(process)
    return sid is not None and sid == _own_sid()


def tcp_peer_pid(peer_port: int, local_port: int) -> int | None:
    """The process whose TCP socket on `peer_port` is connected to our `local_port`."""
    for family, row in ((socket.AF_INET, _Tcp4), (socket.AF_INET6, _Tcp6)):
        for r in _rows(_iphlpapi.GetExtendedTcpTable, family, _TCP_TABLE_OWNER_PID_ALL, row):
            if _port(r.local_port) == peer_port and _port(r.remote_port) == local_port:
                return r.pid
    return None


def udp_port_pid(port: int) -> int | None:
    """The process whose UDP socket is bound to `port`."""
    for family, row in ((socket.AF_INET, _Udp4), (socket.AF_INET6, _Udp6)):
        for r in _rows(_iphlpapi.GetExtendedUdpTable, family, _UDP_TABLE_OWNER_PID, row):
            if _port(r.local_port) == port:
                return r.pid
    return None


# Who may write a directory LDS loads binaries from (an LDS build's or prefix's): the Windows form of a root-owned /opt
_SE_FILE_OBJECT, _OWNER_DACL = 1, 0x1 | 0x4  # OWNER_ and DACL_SECURITY_INFORMATION
# FILE_WRITE_DATA/ADD_FILE, APPEND_DATA/ADD_SUBDIRECTORY, WRITE_EA, DELETE_CHILD, WRITE_ATTRIBUTES, DELETE, WRITE_DAC,
# WRITE_OWNER, GENERIC_ALL, GENERIC_WRITE
_WRITE_MASK = 0x2 | 0x4 | 0x10 | 0x40 | 0x100 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000
_INHERIT_ONLY = 0x8
# SYSTEM, Administrators, TrustedInstaller: who may change any file anyway; OWNER RIGHTS and CREATOR OWNER: the owner,
# which must be one of these or this user (Python 3.13's os.mkdir(path, 0o700) grants OWNER RIGHTS)
_TRUSTED = {"S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464", "S-1-3-4",
            "S-1-3-0"}  # fmt: skip
_advapi32.GetNamedSecurityInfoW.argtypes = (wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
                                            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                            ctypes.POINTER(ctypes.c_void_p))  # fmt: skip
_advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
_advapi32.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
_advapi32.GetAce.argtypes = (ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
_kernel32.LocalFree.argtypes = (ctypes.c_void_p,)


class _AclHeader(ctypes.Structure):  # ACL
    _fields_ = [("revision", ctypes.c_ubyte), ("sbz1", ctypes.c_ubyte), ("size", wintypes.WORD),
                ("count", wintypes.WORD), ("sbz2", wintypes.WORD)]  # fmt: skip


class _Ace(ctypes.Structure):  # ACCESS_ALLOWED_ACE without SidStart, which follows Mask
    _fields_ = [("type", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("size", wintypes.WORD), ("mask", wintypes.DWORD)]


def _sid_string(sid: int) -> str:
    out = wintypes.LPWSTR()
    if not _advapi32.ConvertSidToStringSidW(sid, ctypes.byref(out)):
        return ""
    try:
        return out.value or ""
    finally:
        _kernel32.LocalFree(out)


@functools.cache
def _own_sid_string() -> str:
    own = _own_sid()
    if not own:
        return ""
    buf = ctypes.create_string_buffer(own)  # alive while the conversion reads it
    return _sid_string(ctypes.addressof(buf))


def others_may_write(path: str) -> str | None:
    """Who other than this user, SYSTEM, Administrators and TrustedInstaller owns `path` or may change it (its DACL's
    allowing entries with a write right): None when nobody; a description otherwise, or when it cannot be read."""
    return _others(path, _WRITE_MASK)


def others_may_open(path: str) -> str | None:
    """As others_may_write, for any access at all (reading included): None when `path` is private to this user."""
    return _others(path, 0xFFFFFFFF)


def make_private(path: str) -> None:
    """`path` (a directory) and what it will hold only for this user, SYSTEM and Administrators (the 0700 of POSIX):
    its own ACL, without the inherited entries (C:\\ lets every user change what is created under it)."""
    if others_may_open(path) is None:
        return
    import subprocess

    user = f"*{_own_sid_string()}"
    subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
                    f"{user}:(OI)(CI)F", "/Q"], check=True, capture_output=True)  # fmt: skip


def _others(path: str, mask: int) -> str | None:
    owner, dacl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    err = _advapi32.GetNamedSecurityInfoW(path, _SE_FILE_OBJECT, _OWNER_DACL, ctypes.byref(owner), None,
                                          ctypes.byref(dacl), None, ctypes.byref(sd))  # fmt: skip
    if err:
        return f"its security descriptor cannot be read (error {err})"
    try:
        trusted = _TRUSTED | ({me} if (me := _own_sid_string()) else set())
        if (who := _sid_string(owner.value)) not in trusted:
            return f"it is owned by {who}"
        if not dacl.value:
            return "it has no DACL: everyone may change it"
        for i in range(_AclHeader.from_address(dacl.value).count):
            ace = ctypes.c_void_p()
            if not _advapi32.GetAce(dacl, i, ctypes.byref(ace)):
                return "its DACL cannot be read"
            a = _Ace.from_address(ace.value)
            if a.type not in (0, 5, 9, 11) or a.flags & _INHERIT_ONLY or not a.mask & mask:  # allowing ones
                continue
            if a.type != 0:  # object and callback entries: their SID is elsewhere; fail closed
                return f"an access entry of type {a.type} may change it"
            if (who := _sid_string(ace.value + ctypes.sizeof(_Ace))) not in trusted:
                return f"{who} may change it"
        return None
    finally:
        _kernel32.LocalFree(sd)


# The CPU's instruction sets in /proc/cpuinfo's names (lds.runtime.browser.emulation.host_cpu_flags): CPUID's bits, run
# from a few bytes of x86-64 code (Win64 ABI: leaf in ecx, subleaf in edx, the four registers to [r8]); AVX's and
# AVX-512's only when Windows saves their registers (IsProcessorFeaturePresent).
_CPUID_CODE = bytes.fromhex("534d89c189c889d10fa241890141895904418949084189510c5bc3")
_LEAF1_ECX = {"sse4_1": 19, "fma": 12, "avx": 28, "f16c": 29}
_LEAF7_EBX = {"bmi1": 3, "avx2": 5, "bmi2": 8, "avx512f": 16, "avx512dq": 17, "avx512cd": 28, "avx512bw": 30,
              "avx512vl": 31}  # fmt: skip
_PF_AVX, _PF_AVX512F = 39, 41  # PF_AVX_INSTRUCTIONS_AVAILABLE, PF_AVX512F_INSTRUCTIONS_AVAILABLE


def cpu_flags() -> frozenset[str]:
    """This x86-64 CPU's flags of _LEAF1_ECX and _LEAF7_EBX; empty on another architecture or when it cannot run."""
    import platform

    if platform.machine().lower() not in ("amd64", "x86_64"):
        return frozenset()
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.VirtualAlloc.restype, k32.VirtualAlloc.argtypes = ctypes.c_void_p, (ctypes.c_void_p, ctypes.c_size_t,
                                                                            wintypes.DWORD, wintypes.DWORD)  # fmt: skip
    k32.VirtualFree.argtypes = (ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD)
    mem = k32.VirtualAlloc(None, len(_CPUID_CODE), 0x3000, 0x40)  # MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE
    if not mem:
        return frozenset()
    try:
        ctypes.memmove(mem, _CPUID_CODE, len(_CPUID_CODE))
        cpuid = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32 * 4))(mem)

        def regs(leaf: int, sub: int = 0) -> list[int]:
            out = (ctypes.c_uint32 * 4)()
            cpuid(leaf, sub, ctypes.byref(out))
            return list(out)  # eax, ebx, ecx, edx

        top = regs(0)[0]
        ecx1 = regs(1)[2] if top >= 1 else 0
        ebx7 = regs(7)[1] if top >= 7 else 0
    finally:
        k32.VirtualFree(mem, 0, 0x8000)  # MEM_RELEASE
    flags = {n for n, bit in _LEAF1_ECX.items() if ecx1 >> bit & 1}
    flags |= {n for n, bit in _LEAF7_EBX.items() if ebx7 >> bit & 1}
    if not k32.IsProcessorFeaturePresent(_PF_AVX):  # the OS does not save the YMM registers
        flags -= {"avx", "avx2", "fma", "f16c"} | {n for n in flags if n.startswith("avx512")}
    if not k32.IsProcessorFeaturePresent(_PF_AVX512F):
        flags -= {n for n in flags if n.startswith("avx512")}
    return frozenset(flags)


def screen_pixels() -> tuple[int, int]:
    """This session's primary screen in physical pixels, as a per-monitor DPI-aware Chromium places its window (a
    DPI-unaware caller would get them scaled by the display's setting)."""
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
    old = u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    try:
        return u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)  # SM_CXSCREEN, SM_CYSCREEN
    finally:
        if old:
            u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))


def interactive_desktop() -> bool:
    """Whether this process's window station is the interactive one (WinSta0: a logged-on desktop); a service's or an
    SSH session's is not, and a browser window there is drawn nowhere (no display, as Linux without DISPLAY)."""
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetProcessWindowStation.restype = wintypes.HANDLE
    u32.GetUserObjectInformationW.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.DWORD))  # fmt: skip
    station = u32.GetProcessWindowStation()
    name = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD()
    if not station or not u32.GetUserObjectInformationW(station, 2, name, ctypes.sizeof(name), ctypes.byref(needed)):
        return False  # UOI_NAME
    return name.value.lower() == "winsta0"


# This user's desktop session (lds.platform.desktop): Windows' sessions and their processes (WTS), and a process started
# there by an on-demand Task Scheduler task with this user's interactive token: no password, no stored credentials
# (CreateProcessWithTokenW puts the process in the caller's session; CreateProcessAsUser needs SeTcbPrivilege's
# WTSQueryUserToken or SeAssignPrimaryTokenPrivilege, which an elevated administrator lacks)
_wtsapi32 = ctypes.WinDLL("wtsapi32")
_wtsapi32.WTSEnumerateSessionsW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
)
_wtsapi32.WTSEnumerateProcessesW.argtypes = _wtsapi32.WTSEnumerateSessionsW.argtypes
_wtsapi32.WTSFreeMemory.argtypes = (ctypes.c_void_p,)


class _WtsSession(ctypes.Structure):  # WTS_SESSION_INFOW
    _fields_ = [("id", wintypes.DWORD), ("station", wintypes.LPWSTR), ("state", ctypes.c_int)]


class _WtsProcess(ctypes.Structure):  # WTS_PROCESS_INFOW
    _fields_ = [("session", wintypes.DWORD), ("pid", wintypes.DWORD), ("name", wintypes.LPWSTR),
                ("sid", ctypes.c_void_p)]  # fmt: skip


def _wts(fn, row: type[ctypes.Structure], read) -> list:
    """`read` of each row fn (WTSEnumerateSessionsW, WTSEnumerateProcessesW) lists, before its memory is freed."""
    buf, count = ctypes.c_void_p(), wintypes.DWORD()
    if not fn(None, 0, 1, ctypes.byref(buf), ctypes.byref(count)):  # WTS_CURRENT_SERVER_HANDLE, reserved, version 1
        return []
    try:
        return [read(r) for r in (row * count.value).from_address(buf.value)] if count.value else []
    finally:
        _wtsapi32.WTSFreeMemory(buf)


def sessions() -> tuple[list[tuple[int, int]], list[tuple[int, int, str, bool]]]:
    """Windows' sessions (id, WTS_CONNECTSTATE_CLASS) and their processes (session, pid, image name, this user's)."""
    own = _own_sid()

    def mine(sid: int | None) -> bool:
        return bool(own and sid) and ctypes.string_at(sid, _advapi32.GetLengthSid(sid)) == own

    listed = _wts(_wtsapi32.WTSEnumerateSessionsW, _WtsSession, lambda s: (s.id, s.state))
    procs = _wts(_wtsapi32.WTSEnumerateProcessesW, _WtsProcess, lambda p: (p.session, p.pid, p.name or "", mine(p.sid)))
    return listed, procs


_wtsapi32.WTSQuerySessionInformationW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
)


def session_protocol(session: int | None = None) -> str:
    """How a Windows session (this process' own with None) is connected: "console", "rdp" (a remote client: an RDP
    session's default adapter is the Basic Render Driver, software, unless the RDS hardware-adapter policy is set) or
    "unknown" (WTSClientProtocolType: 0 the console, 1 ICA, 2 RDP)."""
    buf, size = ctypes.c_void_p(), wintypes.DWORD()
    sid = 0xFFFFFFFF if session is None else session  # WTS_CURRENT_SESSION
    if not _wtsapi32.WTSQuerySessionInformationW(None, sid, 16, ctypes.byref(buf), ctypes.byref(size)):
        return "unknown"
    try:
        kind = ctypes.c_ushort.from_address(buf.value).value if buf.value and size.value >= 2 else None
    finally:
        _wtsapi32.WTSFreeMemory(buf)
    return "unknown" if kind is None else "console" if kind == 0 else "rdp"


_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>5</Priority></Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command><Arguments>{arguments}</Arguments>
    <WorkingDirectory>{cwd}</WorkingDirectory></Exec></Actions>
</Task>"""


def start_in_session(argv: list[str], cwd: str, workdir: Path) -> Callable[[], None]:
    """Start `argv` in this user's interactive session (Task Scheduler runs an InteractiveToken task there: at normal
    priority (5, not a task's default 7), no time limit, as this process' elevation); returns the task's deletion,
    for once the process has started (its processes run on). `workdir`: a private directory for the task's XML."""
    import secrets
    import subprocess
    from xml.sax.saxutils import escape

    name = rf"\LDS\desktop-{secrets.token_hex(6)}"
    xml = workdir / "task.xml"
    xml.write_text(_TASK.format(user=_own_sid_string(), command=escape(argv[0]), cwd=escape(cwd),
                                arguments=escape(subprocess.list2cmdline(argv[1:]))), encoding="utf-16")  # fmt: skip
    run = functools.partial(subprocess.run, capture_output=True, creationflags=0x08000000)  # CREATE_NO_WINDOW

    def delete() -> None:
        run(["schtasks", "/delete", "/tn", name, "/f"])

    try:
        run(["schtasks", "/create", "/tn", name, "/xml", str(xml), "/f"], check=True)
        run(["schtasks", "/run", "/tn", name], check=True)
    except subprocess.CalledProcessError as e:
        delete()
        raise OSError(f"Task Scheduler did not start it: {e.stdout.decode(errors='replace').strip()}") from e
    finally:
        xml.unlink(missing_ok=True)
    return delete


# No desktop session at all (a service, an SSH login): Chromium headed on a window station and desktop of its own, not
# headless (fewer headless traits), and not on the shared one of the service or login (its clipboard, atoms, hooks)
_WINSTA_ALL_ACCESS, _GENERIC_ALL = 0x37F, 0x10000000
_private: list[int] = []  # this process' window station and desktop, open while it runs


def _user32() -> ctypes.WinDLL:
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    for fn in (u32.CreateWindowStationW, u32.CreateDesktopW, u32.GetProcessWindowStation):
        fn.restype = wintypes.HANDLE
    u32.CreateWindowStationW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
    u32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                   wintypes.DWORD, ctypes.c_void_p)  # fmt: skip
    for fn in (u32.SetProcessWindowStation, u32.SetThreadDesktop, u32.CloseWindowStation, u32.CloseDesktop):
        fn.argtypes = (wintypes.HANDLE,)
    return u32


@functools.cache
def private_desktop_screen() -> tuple[int, int] | None:
    """The screen of a window station this user may create (use_private_desktop) in pixels: this session's display
    (a service's or an SSH login's: 1024x768), to which Windows clamps a larger window; None when it may create none."""
    u32 = _user32()
    station = u32.CreateWindowStationW(f"lds-probe-{os.getpid()}", 0, _WINSTA_ALL_ACCESS, None)  # None: the logon's
    if not station:
        return None
    u32.CloseWindowStation(station)
    return u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)  # SM_CXSCREEN, SM_CYSCREEN


def use_private_desktop(name: str) -> None:
    """This process' window station and this thread's desktop a new pair ("lds-<name>\\default"): the processes this
    thread starts next get them (CreateProcess without lpDesktop). OSError when Windows refuses (nothing changed)."""
    u32 = _user32()
    old = u32.GetProcessWindowStation()
    station = u32.CreateWindowStationW(f"lds-{name}", 0, _WINSTA_ALL_ACCESS, None)
    if not station or not u32.SetProcessWindowStation(station):
        err = ctypes.get_last_error()
        if station:
            u32.CloseWindowStation(station)
        raise ctypes.WinError(err)
    desk = u32.CreateDesktopW("default", None, None, 0, _GENERIC_ALL, None)
    if not desk or not u32.SetThreadDesktop(desk):
        err = ctypes.get_last_error()
        u32.SetProcessWindowStation(old)
        if desk:
            u32.CloseDesktop(desk)
        u32.CloseWindowStation(station)
        raise ctypes.WinError(err)
    _private.extend((station, desk))


def shared_font_files() -> list[str]:
    """The font files Windows' packages share with every app (uap7:SharedFonts in their AppxManifest.xml), which
    DirectWrite and so Chrome list beside Windows\\Fonts: Windows Terminal's Cascadia Code and Mono. The newest staged
    version of each package; none where this user may not list WindowsApps (not an administrator)."""
    import xml.etree.ElementTree as ET

    def version(d: Path) -> tuple[int, ...]:  # Name_Version_Arch_ResourceId_PublisherId
        return tuple(int(v) for v in [*d.name.split("_"), ""][1].split(".") if v.isdigit())

    newest: dict[tuple[str, str], Path] = {}
    root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "WindowsApps"
    with contextlib.suppress(OSError):
        for d in sorted((m.parent for m in root.glob("*/AppxManifest.xml")), key=version):
            parts = d.name.split("_")
            newest[(parts[0], parts[2] if len(parts) > 2 else "")] = d
    out: list[str] = []
    for d in newest.values():
        with contextlib.suppress(OSError, ET.ParseError):
            manifest = ET.parse(d / "AppxManifest.xml")  # noqa: S314 - an installed package's, admin-written
            fonts = manifest.getroot().iterfind(".//{*}SharedFonts/{*}Font")
            out += [str(d / f.get("File", "")) for f in fonts if f.get("File")]
    return out
