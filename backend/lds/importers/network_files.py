"""Import WireGuard `.conf`, OpenVPN `.ovpn` and OpenSSH `config` files as network configs (nothing runs,
nothing connects; key material goes to the SecretManager)."""

from __future__ import annotations

import shlex
from typing import Any

from lds.core.errors import LdsError
from lds.network.manager import NetworkManager, validate_body
from lds.network.vpn import openvpn, wireguard
from lds.security.secrets import REF_PREFIX

MAX_FILE = 256 * 1024
# ssh_config keywords that execute commands or pull in other files: refused.
SSH_FORBIDDEN = {
    "proxycommand",
    "localcommand",
    "permitlocalcommand",
    "match",
    "include",
    "knownhostscommand",
    "remotecommand",
}
SSH_IGNORED = {
    "identitiesonly",
    "addkeystoagent",
    "usekeychain",
    "stricthostkeychecking",
    "userknownhostsfile",
    "forwardagent",
    "compression",
    "loglevel",
    "controlmaster",
    "controlpath",
    "controlpersist",
    "dynamicforward",
    "requesttty",
    "sendenv",
    "setenv",
    "serveralivecountmax",
    "connecttimeout",
    "hostkeyalgorithms",
    "pubkeyacceptedkeytypes",
    "pubkeyacceptedalgorithms",
    "ciphers",
    "macs",
    "kexalgorithms",
    "preferredauthentications",
    "proxyjump",
}


def detect_kind(filename: str, text: str) -> str:
    low = text.lower()
    if filename.lower().endswith(".ovpn") or ("\nremote " in f"\n{low}" and "client" in low):
        return "openvpn"
    if "[interface]" in low and "[peer]" in low:
        return "wireguard"
    if any(line.strip().lower().startswith("host ") for line in text.splitlines()):
        return "ssh_config"
    raise LdsError("unknown_format", f"{filename}: not a WireGuard, OpenVPN or OpenSSH config")


def parse_ssh_config(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    hosts: list[dict[str, Any]] = []
    warnings: list[str] = []
    current: dict[str, Any] | None = None
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.replace("=", " ", 1).split(None, 1)
        key = parts[0].lower()
        value = parts[1].strip() if len(parts) > 1 else ""
        if key in SSH_FORBIDDEN:
            raise LdsError("ssh_forbidden", f"line {n}: {parts[0]} runs commands or includes files; not accepted")
        if key == "host":
            try:
                patterns = shlex.split(value)
            except ValueError as e:
                raise LdsError("bad_ssh_config", f"line {n}: invalid Host quoting: {e}", status=422) from e
            concrete = [p for p in patterns if not any(c in p for c in "*?!")]
            current = {"alias": concrete[0], "options": {}} if concrete else None
            if current:
                hosts.append(current)
            else:
                warnings.append(f"line {n}: wildcard block 'Host {value}' skipped")
            continue
        if current is None:
            continue
        if key in SSH_IGNORED:
            if key == "proxyjump":
                warnings.append(f"{current['alias']}: ProxyJump is not supported and was ignored")
            continue
        current["options"].setdefault(key, []).append(value)
    out = []
    for h in hosts:
        o = h["options"]
        unknown = set(o) - {"hostname", "user", "port", "identityfile", "serveraliveinterval", "localforward"}
        for spec in o.get("localforward", []):
            warnings.append(
                f"{h['alias']}: LocalForward {spec} not imported: LDS does not start SSH local forwards (UNSUPPORTED)"
            )
        for k in sorted(unknown):
            warnings.append(f"{h['alias']}: {k} ignored")
        try:
            port = int(o.get("port", ["22"])[0])
            keepalive_s = int(o.get("serveraliveinterval", ["15"])[0])
        except ValueError as e:
            raise LdsError(
                "bad_ssh_config", f"{h['alias']}: Port and ServerAliveInterval must be integers", status=422
            ) from e
        ssh: dict[str, Any] = {
            "host": o.get("hostname", [h["alias"]])[0],
            "port": port,
            "username": o.get("user", [""])[0],
            "auth": "key" if "identityfile" in o else "agent",
            "keepalive_s": keepalive_s,
        }
        if "identityfile" in o:
            # The file is not read: an imported config must not make LDS pick up arbitrary local files.
            warnings.append(f"{h['alias']}: IdentityFile {o['identityfile'][0]} not read; paste the key in LDS")
        if not ssh["username"]:
            warnings.append(f"{h['alias']}: no User; set the username before use")
        out.append({"name": h["alias"], "ssh": ssh})
    return out, warnings


async def import_network_file(
    nm: NetworkManager, filename: str, data: bytes, name: str | None, actor: str, *, dry_run: bool = False
) -> dict[str, Any]:
    if len(data) > MAX_FILE:
        raise LdsError("too_large", "network config files are limited to 256 KiB", status=413)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise LdsError("bad_encoding", "config must be UTF-8") from e
    kind = detect_kind(filename, text)
    base = name or filename.rsplit("/", 1)[-1].rsplit(".", 1)[0] or kind
    bodies: list[dict[str, Any]] = []
    warnings: list[str] = []
    if kind == "wireguard":
        parsed = wireguard.parse_conf(text)
        warnings += parsed["warnings"]
        bodies.append(
            {
                "name": base,
                "kind": "wireguard",
                "wireguard": parsed["settings"],
                "dns_servers": parsed["settings"]["dns"][:4],
                "notes": f"imported from {filename}; public key {parsed['public_key']}",
            }
        )
    elif kind == "openvpn":
        parsed = openvpn.parse_ovpn(text)
        warnings += parsed["warnings"]
        bodies.append(
            {
                "name": base,
                "kind": "openvpn",
                "openvpn": {"config": parsed["config"], "remotes": parsed["remotes"]},
                "_inline": parsed["inline"],
                "notes": f"imported from {filename}",
            }
        )
    else:
        hosts, warnings = parse_ssh_config(text)
        for h in hosts:
            bodies.append({"name": h["name"], "kind": "ssh", "ssh": h["ssh"], "notes": f"imported from {filename}"})
    preview = []
    for b in bodies:
        inline = b.pop("_inline", None)
        check = dict(b)
        if b["kind"] == "ssh" and not b["ssh"]["username"]:
            check = {**b, "ssh": {**b["ssh"], "username": "-"}}
        validate_body(check)
        preview.append({"name": b["name"], "kind": b["kind"], "inline_blocks": sorted(inline or {})})
        if dry_run:
            continue
        if inline:
            refs = {}
            for tag, pem in inline.items():
                secret = await nm.secrets.create(f"{b['name']}: <{tag}>", "openvpn_key", pem)
                refs[tag] = REF_PREFIX + secret.id
            b["openvpn"]["inline_refs"] = refs
        if b["kind"] == "ssh" and not b["ssh"]["username"]:
            b["ssh"]["username"] = "change-me"
        row = await nm.create(validate_body(b), actor)
        preview[-1]["id"] = row.id
    return {"kind": kind, "networks": preview, "warnings": warnings, "dry_run": dry_run}
