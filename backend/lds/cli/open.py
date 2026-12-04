"""`lds open URL` and `lds default-browser enable|disable|status` (lds.desktop)."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any

from lds.core.config import Settings
from lds.core.errors import LdsError


def add_parsers(sub: Any) -> None:
    o = sub.add_parser("open", help="open a link in a profile: the one set for links, or chosen in the LDS UI")
    o.add_argument("url")
    o.add_argument("--profile", help="this profile instead of the one set for links")
    o.set_defaults(fn=cmd_open)
    d = sub.add_parser("default-browser", help="make LDS the desktop's default browser (XDG), or stop")
    d.add_argument("action", choices=["enable", "disable", "status"])
    d.set_defaults(fn=cmd_default_browser)


def cmd_open(args: argparse.Namespace, settings: Settings) -> int:
    from lds.cli.main import Client

    body = {"url": args.url, **({"profile_id": args.profile} if args.profile else {})}
    res = Client(settings).call("POST", "/open", json=body)
    if res["status"] == "choose":
        print("choose a profile for the link in the LDS UI (or set one in Settings → Links)", file=sys.stderr)
    else:
        print(f"opened in profile {res['profile_id']}", file=sys.stderr)
    return 0


def command(settings: Settings) -> list[str]:
    """How the desktop runs this LDS: its own `lds` with its data directory and port."""
    exe = Path(sys.argv[0]).resolve()
    base = [str(exe)] if exe.name == "lds" else [shutil.which("lds") or sys.executable]
    if base[0] == sys.executable:
        base += ["-m", "lds.cli.main"]
    return [*base, "--data-dir", str(settings.data_dir), "--port", str(settings.port)]


def cmd_default_browser(args: argparse.Namespace, settings: Settings) -> int:
    from lds import desktop
    from lds.cli.main import _print

    try:
        if args.action == "enable":
            _print(desktop.enable(settings.data_dir, command(settings)))
        elif args.action == "disable":
            _print(desktop.disable(settings.data_dir))
        else:
            _print(desktop.status())
    except LdsError as e:
        sys.exit(f"{e.code}: {e.message}" + (f"\nhint: {e.hint}" if e.hint else ""))
    return 0
