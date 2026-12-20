"""Packaged helper unit and example config: the service can write profile data and start without optional dirs."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _unit_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or line.startswith("["):
            continue
        key, _, value = line.partition("=")
        values[key] = value
    return values


def test_helper_unit_writes_home_profile_data_and_optional_vpn_dirs():
    unit = _unit_values((ROOT / "packaging/systemd/lds-helper.service").read_text(encoding="utf-8"))
    assert unit["ProtectHome"] == "no"
    paths = unit["ReadWritePaths"].split()
    assert "/run" in paths and "/dev" in paths
    # optional at start (226/NAMESPACE otherwise); /etc is read-only to the helper, so its own directories are made
    # before it starts (ExecStartPre "+": outside the sandbox)
    assert "-/etc/netns" in paths and "-/etc/wireguard" in paths and "-/etc/apparmor.d" in paths
    assert unit["ExecStartPre"] == "+/bin/mkdir -p /etc/netns /etc/wireguard"
    assert unit["KillMode"] == "process"


def test_helper_example_names_the_build_the_install_guide_installs():
    example = (ROOT / "packaging/helper.toml.example").read_text(encoding="utf-8")
    install = (ROOT / "docs/INSTALL.md").read_text(encoding="utf-8")
    installed = set(re.findall(r"/opt/lds-chromium-([\d.]+)", install))
    assert len(installed) == 1, installed  # one build throughout the guide
    assert re.findall(r'apparmor_prefixes = \["/opt/lds-chromium-([\d.]+)"\]', example) == sorted(installed)
