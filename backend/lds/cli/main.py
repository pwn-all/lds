"""`lds` command line: run the server, check the installation, drive the local API."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from lds.core.config import Settings, load_settings
from lds.core.errors import LdsError


def _print(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _table(rows: list[dict[str, Any]], cols: list[str]) -> None:
    if not rows:
        print("(none)")
        return
    widths = {c: max(len(c), *(len(str(r.get(c, ""))[:60]) for r in rows)) for c in cols}
    print("  ".join(c.upper().ljust(widths[c]) for c in cols))
    for r in rows:
        print("  ".join(str(r.get(c, ""))[:60].ljust(widths[c]) for c in cols))


class Client:
    def __init__(self, settings: Settings) -> None:
        import httpx

        token_file = settings.data_dir / "cli-token"
        if not token_file.exists():
            sys.exit(f"no CLI token at {token_file}; start the server once with `lds serve`")
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{settings.port}/api/v1",
            timeout=120,
            headers={"Authorization": f"Bearer {token_file.read_text(encoding='utf-8').strip()}"},
        )

    def call(self, method: str, path: str, *, raw: bool = False, **kw: Any) -> Any:
        import httpx

        try:
            r = self.http.request(method, path, **kw)
        except httpx.ConnectError:
            sys.exit("cannot reach the LDS server; is `lds serve` running?")
        if r.status_code >= 400:
            try:
                err = r.json()
            except ValueError:
                err = {"message": r.text}
            msg = f"error {r.status_code}: {err.get('code', '')} {err.get('message', '')}"
            if err.get("hint"):
                msg += f"\nhint: {err['hint']}"
            if err.get("details"):
                msg += "\n" + json.dumps(err["details"], indent=2, default=str)
            sys.exit(msg)
        if raw:
            return r.content
        return r.json() if r.content else None


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from lds.api.app import create_app
    from lds.core.container import Container
    from lds.core.logging import configure_logging, get_logger
    from lds.platform import user
    from lds.security.secrets import master_key_wrapped

    if user.privileged() and not (args.allow_root or settings.allow_root):
        sys.exit(
            "refusing to run the LDS server as root; run it as a regular user "
            "(privileged work goes to lds-helper) or pass --allow-root inside a container"
        )
    configure_logging(settings.data_dir / "logs" / "server.log", args.log_level)
    container = Container(settings)
    try:
        passphrase = _master_passphrase(settings)
        container.secrets.unlock(passphrase)  # no master.key yet: the one created later is wrapped with it
    except LdsError as e:
        sys.exit(f"{e.code}: {e.message}" + (f"\nhint: {e.hint}" if e.hint else ""))
    if passphrase and container.secrets.key_path.exists() and not master_key_wrapped(container.secrets.key_path):
        print("a master.key passphrase is set, but master.key has none: see `lds secrets passphrase`", file=sys.stderr)
    app = create_app(container)
    log = get_logger("lds.serve")

    async def announce() -> None:
        await asyncio.sleep(0)

    url = f"http://{settings.host}:{settings.port}/"
    print(f"LDS {settings.data_dir} -> {url}", file=sys.stderr)
    setup_file = settings.data_dir / "setup-token"
    if setup_file.exists() or not (settings.data_dir / "lds.db").exists():
        print(f"First run: the setup link is printed once the server is up (token in {setup_file})", file=sys.stderr)
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        ws_max_size=64 * 1024 * 1024,
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=10,  # then its requests are cancelled: no connection holds a stop forever
    )
    server = uvicorn.Server(config)

    async def run() -> None:
        task = asyncio.create_task(server.serve())
        while not server.started and not task.done():
            await asyncio.sleep(0.1)
        if container.setup_token:
            print(f"Open {url}#/setup?token={container.setup_token} to create the administrator", file=sys.stderr)
        log.info("server_started", url=url)
        await task

    with contextlib.suppress(KeyboardInterrupt):  # Ctrl+C: uvicorn has shut down already, no traceback
        asyncio.run(run())
    return 0


def _master_passphrase(settings: Settings, prompt: str = "master.key passphrase: ") -> str | None:
    """Passphrase of a wrapped master.key: environment, file, or (in a terminal) a prompt."""
    import getpass

    from lds.security.secrets import master_key_passphrase, master_key_wrapped

    value = master_key_passphrase(settings.master_key_passphrase_file)
    if value is None and master_key_wrapped(settings.data_dir / "master.key") and sys.stdin.isatty():
        value = getpass.getpass(prompt)
    return value


def cmd_secrets(args: argparse.Namespace, settings: Settings) -> int:
    """Set, change or remove the master.key passphrase (the key itself stays: secrets need no re-encryption)."""
    import getpass

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from lds.core.paths import ensure_private_dir, lock_data_dir
    from lds.security.secrets import choose_backend, read_master_key, write_master_key

    ensure_private_dir(settings.data_dir)
    try:
        fd = lock_data_dir(settings.data_dir)  # a running server could create master.key meanwhile
    except LdsError:
        sys.exit("stop the LDS server first (it holds the data directory)")
    try:
        backend, why = choose_backend(settings.data_dir, settings.secrets_backend)
        if backend != "file":
            sys.exit(
                f"secrets use the OS keyring ({why}); a passphrase protects master.key, i.e. secrets_backend = file"
            )
        path = settings.data_dir / "master.key"
        key = read_master_key(path, _master_passphrase(settings, "current passphrase: ")) if path.exists() else None
        new = None
        if not args.remove:
            new = getpass.getpass("new passphrase (8+ characters): ")
            if new != getpass.getpass("repeat: "):
                sys.exit("passphrases do not match; master.key unchanged")
        elif key is None:
            sys.exit("there is no master.key yet")
        write_master_key(path, key or AESGCM.generate_key(bit_length=256), new)
        print(
            f"{path}: " + ("wrapped with the new passphrase" if new else "passphrase removed (file permissions only)")
        )
    except LdsError as e:
        sys.exit(f"{e.code}: {e.message}; master.key unchanged")
    finally:
        os.close(fd)
    return 0


def cmd_doctor(_args: argparse.Namespace, settings: Settings) -> int:
    from lds.diagnostics.service import font_manifest_check, policy_check, sandbox_check, tls_check
    from lds.runtime.browser.discovery import (
        build_warnings,
        candidate_check,
        candidate_paths,
        latest_candidate,
        lds_patch_info,
        read_version,
        refusal,
    )
    from lds.services.consistency import NO_BUILD, NO_BUILD_HINT

    async def run() -> int:
        import shutil as sh

        bad = 0
        found = candidate_paths([settings.chromium_path] if settings.chromium_path else [])
        print(f"data dir      {settings.data_dir}")
        from lds.platform import user

        print(f"user          {user.label()}" + ("  WARNING: root" if user.privileged() else ""))
        verified, infos = [], []
        for b in found:
            print(f"chromium      {await read_version(b.path)}  {b.path} ({b.source})")
            info = await asyncio.to_thread(lds_patch_info, b.path)
            verified += [b] if not refusal(info) else []
            infos.append(info)
            for _name, message, hint in build_warnings(info, settings.engine_max_age_days):
                print(f"              WARNING: {message}\n              hint: {hint}")
        if not verified:
            print(f"chromium      MISSING  {NO_BUILD}\n              hint: {NO_BUILD_HINT}")
            bad += 1
        if report := latest_candidate(settings.autobuild_state_dir, infos):
            status, line, tip = candidate_check(report)
            print(f"candidate     {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        if verified:
            sb = await sandbox_check(str(verified[0].path))
            print(f"sandbox       {sb['status'].upper()}  {sb['message']}")
            if sb.get("hint"):
                print(f"              hint: {sb['hint']}")
            bad += sb["status"] != "ok"
            from lds.runtime.browser import gpu
            from lds.runtime.browser.manager import display_available, gpu_context

            here = display_available()
            seen = await gpu.probe(verified[0].path, here)
            context = gpu_context("display" if here else str((seen or {}).get("gpu.probe")), None)
            status, line, tip = gpu.doctor_check(seen, context=context)
            print(f"webgl         {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        from lds.runtime import webkit

        state, detail = await asyncio.to_thread(webkit.status)  # Safari/iOS verify: the LDS-patched WebKitGTK only
        print(f"webkit        {state.upper()}  {detail}")
        status, line, tip = tls_check()  # cgroup_cpu stays server-side: the CLI is not in lds.service's cgroup
        print(f"tls           {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        locked = bool(verified) and "proxy_locked" in (infos[found.index(verified[0])] or {}).get("features", [])
        status, line, tip = policy_check(locked)
        print(f"policies      {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        from lds.automation.wasm import unavailable as wasm_missing  # WASM flow steps

        print(f"wasm          {'missing: ' + why if (why := wasm_missing()) else 'ok wasmtime (WASM flow steps)'}")
        from lds.media import ffmpeg_tool  # PATH, the package managers' directories, the media extra's

        for tool in ("ffmpeg", "wg", "openvpn", "nft", "ip"):
            path = ffmpeg_tool() if tool == "ffmpeg" else sh.which(tool) or sh.which(tool, path="/usr/sbin:/sbin")
            print(f"{tool:<13} {'ok ' + path if path else 'missing'}")
        xvfb = sh.which("Xvfb")  # a profile without a display runs headed on its own Xvfb, else headless
        print(f"xvfb          {'ok ' + xvfb if xvfb else 'missing (profiles without a display run headless)'}")
        if sys.platform == "linux" and sh.which("fc-list"):  # what profiles with this host's identity show
            from lds.devicelab.fonts import installed_families
            from lds.services.font_presets import desktop_fonts_check

            status, line, tip = desktop_fonts_check(await installed_families(settings.data_dir / "fonts"))
            print(f"fonts         {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        status, line, tip = font_manifest_check(settings.profiles_dir, settings.data_dir / "fonts")
        print(f"font faces    {status.upper()}  {line}" + (f"\n              hint: {tip}" if tip else ""))
        from lds.runtime.android.manager import AndroidRuntimeManager
        from lds.runtime.android.sdk import find_sdk

        sdk = find_sdk(settings.android_sdk_root)
        if sdk is None:
            print("android sdk   missing (set android_sdk_root or ANDROID_SDK_ROOT)")
        else:
            tools = ", ".join(f"{t} {'ok' if sdk.has(t) else 'missing'}" for t in ("adb", "emulator", "avdmanager"))
            print(f"android sdk   {sdk.root}: {tools}; {len(sdk.system_images())} system image(s)")
        kvm = AndroidRuntimeManager.accel_problem("x86_64")
        if kvm and settings.android_software_fallback:
            print(f"kvm           missing ({kvm}; software CPU emulation enabled)")
        else:
            print(f"kvm           {'missing (' + kvm + ')' if kvm else 'ok'}")
        print(f"v4l2loopback  {'ok' if Path('/dev/v4l2loopback').exists() else 'not loaded'}")
        helper = settings.helper_socket
        print(f"lds-helper    {'socket ' + str(helper) if helper.exists() else 'not running (OS isolation off)'}")
        from lds.security.secrets import choose_backend, master_key_wrapped

        backend, why = choose_backend(settings.data_dir, settings.secrets_backend)
        if backend == "file":
            why += "; " + ("passphrase" if master_key_wrapped(settings.data_dir / "master.key") else "no passphrase")
        print(f"secrets       {backend} ({why})")
        return 1 if bad else 0

    return asyncio.run(run())


def _load_doc(path: str) -> Any:
    from lds.importers.config_files import detect_format, parse_text

    p = Path(path)
    return parse_text(p.read_bytes(), detect_format(p.name))


def _profile_password(prompt: str) -> str:
    """A profile password: typed in a terminal, else one line of standard input (never a command-line argument)."""
    import getpass

    value = getpass.getpass(prompt) if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    if not value:
        sys.exit("no password given")
    return value


def cmd_profile(args: argparse.Namespace, settings: Settings) -> int:
    c = Client(settings)
    a = args.action
    if a == "list":
        data = c.call("GET", "/profiles", params={"archived": args.archived})
        _table(data["items"], ["id", "name", "runtime", "group_name", "status", "last_started_at"])
    elif a == "create":
        from lds.importers.config_files import profile_from_doc

        # only what the file sets: the server fills in the rest as for any new profile (protective defaults, e.g.
        # third-party cookies blocked)
        body = profile_from_doc(_load_doc(args.config)).model_dump(mode="json", exclude_unset=True, exclude_none=True)
        _print(c.call("POST", "/profiles", json=body))
    elif a == "get":
        _print(c.call("GET", f"/profiles/{args.id}"))
    elif a == "start":
        # an Android profile waits for its device to boot (up to 600 s): no client timeout
        locked = c.call("GET", f"/profiles/{args.id}")["data_encrypted"]
        unlock = {"password": _profile_password("password: ")} if locked else None
        _print(c.call("POST", f"/profiles/{args.id}/start", params={"wait": True}, json=unlock, timeout=None))
    elif a == "password":
        encrypted = c.call("GET", f"/profiles/{args.id}")["data_encrypted"]
        if args.remove and not encrypted:
            sys.exit("the profile has no password")
        body = {"password": _profile_password("current password: ") if encrypted else None, "new_password": None}
        if not args.remove:
            body["new_password"] = new = _profile_password("new password: ")
            if sys.stdin.isatty() and _profile_password("repeat the new password: ") != new:
                sys.exit("the passwords differ")
        _print(c.call("POST", f"/profiles/{args.id}/password", json=body, timeout=None))
    elif a == "stop":
        _print(c.call("POST", f"/profiles/{args.id}/stop"))
    elif a == "delete":
        _print(c.call("DELETE", f"/profiles/{args.id}", params={"delete_backups": args.delete_backups}))
    elif a == "clone":
        _print(c.call("POST", f"/profiles/{args.id}/clone", json={"count": args.count}))
    elif a == "validate":
        _print(c.call("POST", f"/profiles/{args.id}/validate"))
    elif a == "diagnose":
        _print(c.call("POST", f"/profiles/{args.id}/diagnostics", params={"camera": args.camera}))
    elif a == "export":
        res = c.call(
            "POST",
            f"/profiles/{args.id}/export",
            json={"include_user_data": args.user_data, "passphrase": args.passphrase},
        )
        _print(res)
    elif a == "cookies-export":
        data = c.call("GET", f"/profiles/{args.id}/cookies", params={"format": args.format}, raw=True)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # holds live sessions
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        print(f"wrote {args.output} - NOT encrypted: anyone who has the file can use these sessions", file=sys.stderr)
    elif a == "cookies-import":
        with Path(args.file).open("rb") as f:
            res = c.call(
                "POST",
                f"/profiles/{args.id}/cookies/import",
                files={"file": (Path(args.file).name, f)},
                data={"dry_run": str(args.dry_run).lower()},
            )
        _print(res)
    elif a == "import":
        with Path(args.file).open("rb") as f:
            res = c.call(
                "POST",
                "/imports/package",
                files={"file": (Path(args.file).name, f)},
                data={"mode": args.mode, "passphrase": args.passphrase or ""},
            )
        _print(res)
    return 0


def cmd_network(args: argparse.Namespace, settings: Settings) -> int:
    c = Client(settings)
    if args.action == "list":
        _table(c.call("GET", "/networks"), ["id", "name", "kind", "validation_state", "last_test_at"])
    elif args.action == "create":
        _print(c.call("POST", "/networks", json=_load_doc(args.config)))
    elif args.action == "test":
        body = {
            k: v
            for k, v in {
                "tcp_target": args.tcp,
                "udp_dns_server": args.udp_dns,
                "dns_name": args.dns,
                "ip_echo_url": args.ip_echo,
            }.items()
            if v
        }
        _print(c.call("POST", f"/networks/{args.id}/test", json=body))
    elif args.action == "delete":
        _print(c.call("DELETE", f"/networks/{args.id}"))
    return 0


def cmd_simple(path: str, cols: list[str]) -> Any:
    def run(args: argparse.Namespace, settings: Settings) -> int:
        _table(Client(settings).call("GET", path), cols)
        return 0

    return run


def cmd_job(args: argparse.Namespace, settings: Settings) -> int:
    c = Client(settings)
    if args.action == "list":
        _table(c.call("GET", "/jobs"), ["id", "kind", "status", "progress", "message", "created_at"])
    elif args.action == "get":
        _print(c.call("GET", f"/jobs/{args.id}"))
    elif args.action == "cancel":
        _print(c.call("POST", f"/jobs/{args.id}/cancel"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="lds", description="Local Device Studio")
    ap.add_argument("--data-dir", type=Path, default=None)
    ap.add_argument("--port", type=int, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the local server")
    s.add_argument("--host", default=None)
    s.add_argument("--allow-root", action="store_true")
    s.add_argument("--log-level", default="INFO")
    s.set_defaults(fn=cmd_serve)

    sub.add_parser("doctor", help="check the installation").set_defaults(fn=cmd_doctor)

    sec = sub.add_parser("secrets", help="secret store (server stopped)")
    sp = sec.add_subparsers(dest="action", required=True).add_parser("passphrase", help="set or change it")
    sp.add_argument("--remove", action="store_true", help="store master.key without a passphrase again")
    sec.set_defaults(fn=cmd_secrets)

    p = sub.add_parser("profile", help="browser profiles")
    psub = p.add_subparsers(dest="action", required=True)
    pl = psub.add_parser("list")
    pl.add_argument("--archived", action="store_true")
    psub.add_parser("create").add_argument("--config", required=True)
    for name in ("get", "start", "stop", "validate"):
        psub.add_parser(name).add_argument("id")
    ppw = psub.add_parser("password", help="set, change or remove the password that encrypts the profile's data")
    ppw.add_argument("id")
    ppw.add_argument("--remove", action="store_true", help="decrypt the data and remove the password")
    pdel = psub.add_parser("delete")
    pdel.add_argument("id")
    pdel.add_argument("--delete-backups", action="store_true", help="also its snapshot archives and exported packages")
    pce = psub.add_parser("cookies-export", help="cookies of a running profile (file NOT encrypted)")
    pce.add_argument("id")
    pce.add_argument("--format", default="json", choices=["json", "netscape"])
    pce.add_argument("-o", "--output", required=True)
    pci = psub.add_parser("cookies-import", help="set cookies from a JSON or Netscape file in a running profile")
    pci.add_argument("id")
    pci.add_argument("file")
    pci.add_argument("--dry-run", action="store_true")
    pc = psub.add_parser("clone")
    pc.add_argument("id")
    pc.add_argument("--count", type=int, default=1)
    pd = psub.add_parser("diagnose")
    pd.add_argument("id")
    pd.add_argument("--camera", action="store_true")
    pe = psub.add_parser("export")
    pe.add_argument("id")
    pe.add_argument("--user-data", action="store_true")
    pe.add_argument("--passphrase")
    pi = psub.add_parser("import")
    pi.add_argument("file")
    pi.add_argument("--mode", default="new", choices=["new", "replace", "merge", "dry_run"])
    pi.add_argument("--passphrase")
    p.set_defaults(fn=cmd_profile)

    n = sub.add_parser("network", help="network configs")
    nsub = n.add_subparsers(dest="action", required=True)
    nsub.add_parser("list")
    nsub.add_parser("create").add_argument("--config", required=True)
    nsub.add_parser("delete").add_argument("id")
    nt = nsub.add_parser("test")
    nt.add_argument("id")
    nt.add_argument("--tcp", help="host:port to connect through the network")
    nt.add_argument("--udp-dns", help="ip:port of a DNS server for the SOCKS5 UDP test")
    nt.add_argument("--dns", help="name to resolve through the network")
    nt.add_argument("--ip-echo", help="URL that returns the client IP")
    n.set_defaults(fn=cmd_network)

    cam = sub.add_parser("camera", help="virtual cameras")
    cam.add_subparsers(dest="action", required=True).add_parser("list")
    cam.set_defaults(fn=cmd_simple("/cameras", ["id", "name", "os_label", "backend", "status", "device_path"]))
    dev = sub.add_parser("device", help="Android devices")
    dev.add_subparsers(dest="action", required=True).add_parser("list")
    dev.set_defaults(fn=cmd_simple("/devices", ["id", "name", "avd_name", "system_image", "status"]))
    tpl = sub.add_parser("template", help="device templates")
    tpl.add_subparsers(dest="action", required=True).add_parser("list")
    tpl.set_defaults(fn=cmd_simple("/device-templates", ["id", "name", "kind", "backend", "os", "builtin"]))

    j = sub.add_parser("job", help="background jobs")
    jsub = j.add_subparsers(dest="action", required=True)
    jsub.add_parser("list")
    jsub.add_parser("get").add_argument("id")
    jsub.add_parser("cancel").add_argument("id")
    j.set_defaults(fn=cmd_job)

    from lds.cli import mcp
    from lds.cli import open as links

    links.add_parsers(sub)
    mcp.add_parser(sub)
    from lds.cli import flows  # lds flow list|run

    flows.add_parsers(sub)
    from lds.cli import fonts  # lds fonts sets|fetch

    fonts.add_parsers(sub)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    overrides: dict[str, Any] = {}
    if args.port:
        overrides["port"] = args.port
    if getattr(args, "host", None):
        overrides["host"] = args.host
    settings = load_settings(args.data_dir, **overrides)
    result: int = args.fn(args, settings)
    return result


if __name__ == "__main__":
    sys.exit(main())
