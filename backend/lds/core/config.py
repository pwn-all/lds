"""Settings: defaults < `<data>/config.toml` < `LDS_*` environment variables."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


def default_data_dir() -> Path:
    env = os.environ.get("LDS_DATA_DIR")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "lds"


class Settings(BaseModel):
    data_dir: Path = Field(default_factory=default_data_dir)
    host: str = "127.0.0.1"
    port: int = 8765
    # Extra Host header values accepted besides 127.0.0.1/localhost/[::1] (DNS-rebinding guard).
    allowed_hosts: list[str] = Field(default_factory=list)
    session_ttl_hours: int = 12
    allow_root: bool = False
    chromium_path: Path | None = None
    # at build registration, run each new build once to see whether this machine's GPU renders WebGL (WebGL auto,
    # GPU identity masked); off: nothing is known, so auto keeps the host GPU (tests force a baseline instead)
    gpu_probe: bool = True
    # a session's browser as a window on this user's own desktop session when LDS runs outside it (over SSH, as a
    # service; lds.platform.desktop), and on Windows without one headed on a private window station; off: this
    # process's own display, else an LDS-managed Xvfb (Linux), else headless (tests: no windows on a desktop)
    desktop_session: bool = True
    engine_max_age_days: int = Field(42, ge=1)  # doctor and capabilities warn about an LDS build older than this
    autobuild_state_dir: Path = Path("/var/lib/lds-autobuild")  # reports of packaging/chromium_autobuild.py
    android_sdk_root: Path | None = None
    android_software_fallback: bool = False
    helper_socket: Path = Path("/run/lds-helper.sock")
    max_parallel_browsers: int = 10
    max_parallel_android: int = 2
    min_free_disk_mb: int = 1024
    min_free_ram_mb: int = 512
    start_timeout_s: float = 60.0
    job_workers: int = 4
    snapshot_quota_mb: int = 5120
    # auto: an existing master.key or keyring store is kept; a new installation gets the OS keyring if usable.
    secrets_backend: Literal["auto", "file", "keyring"] = "auto"
    master_key_passphrase_file: Path | None = None  # or LDS_MASTER_KEY_PASSPHRASE, or a prompt in `lds serve`
    # Explicitly configured diagnostic endpoints; empty means "not configured", never a built-in default.
    diag_ip_echo_url: str = ""
    diag_stun_server: str = ""
    diag_quic_probe: str = ""  # QUIC server (host[:443]) for the SOCKS5 UDP check of port 443, e.g. cloudflare-quic.com
    diag_geo_url: str = ""  # JSON IP-geolocation service for network checks (requested through the network)
    diag_ip_echo_field: str = ""  # JSON field of the IP-check answer; empty: the body is the IP
    diag_geoip_db: str = ""  # MaxMind DB (.mmdb) for local geolocation of the exit IP
    diag_geoip_asn_db: str = ""  # MaxMind GeoLite2-ASN (.mmdb): AS number and organisation of the exit IP
    diag_ping_url: str = ""  # fixed-location server for latency checks
    diag_ip6_echo_url: str = ""  # IPv6-only IP check for the profile diagnostics page
    diag_dns_beacon_url: str = ""  # DNS leak beacon: http(s) URL with {token} in the host name
    diag_tls_echo_url: str = ""  # TLS/HTTP2 fingerprint echo for WebKit Device Lab sessions (https)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "lds.db"

    @property
    def profiles_dir(self) -> Path:
        return self.data_dir / "profiles"


_ENV_FIELDS = {
    "LDS_HOST": "host",
    "LDS_PORT": "port",
    "LDS_ALLOWED_HOSTS": "allowed_hosts",
    "LDS_ALLOW_ROOT": "allow_root",
    "LDS_CHROMIUM": "chromium_path",
    "LDS_GPU_PROBE": "gpu_probe",
    "LDS_DESKTOP_SESSION": "desktop_session",
    "LDS_ANDROID_SDK_ROOT": "android_sdk_root",
    "LDS_ANDROID_SOFTWARE_FALLBACK": "android_software_fallback",
    "LDS_HELPER_SOCKET": "helper_socket",
    "LDS_MAX_PARALLEL_BROWSERS": "max_parallel_browsers",
    "LDS_MAX_PARALLEL_ANDROID": "max_parallel_android",
    "LDS_SECRETS_BACKEND": "secrets_backend",
    "LDS_MASTER_KEY_PASSPHRASE_FILE": "master_key_passphrase_file",
    "LDS_DIAG_IP_ECHO_URL": "diag_ip_echo_url",
    "LDS_DIAG_STUN_SERVER": "diag_stun_server",
    "LDS_DIAG_QUIC_PROBE": "diag_quic_probe",
    "LDS_DIAG_GEO_URL": "diag_geo_url",
    "LDS_DIAG_IP_ECHO_FIELD": "diag_ip_echo_field",
    "LDS_DIAG_GEOIP_DB": "diag_geoip_db",
    "LDS_DIAG_GEOIP_ASN_DB": "diag_geoip_asn_db",
    "LDS_DIAG_PING_URL": "diag_ping_url",
    "LDS_DIAG_IP6_ECHO_URL": "diag_ip6_echo_url",
    "LDS_DIAG_DNS_BEACON_URL": "diag_dns_beacon_url",
    "LDS_DIAG_TLS_ECHO_URL": "diag_tls_echo_url",
}


def load_settings(data_dir: Path | None = None, **overrides: object) -> Settings:
    data = data_dir or default_data_dir()
    values: dict[str, object] = {"data_dir": data}
    cfg = data / "config.toml"
    if cfg.is_file():
        values.update(tomllib.loads(cfg.read_text(encoding="utf-8")))
        values["data_dir"] = data
    for env, field in _ENV_FIELDS.items():
        raw = os.environ.get(env)
        if raw is None:
            continue
        if field == "allowed_hosts":
            values[field] = [h.strip() for h in raw.split(",") if h.strip()]
        elif field == "allow_root":
            values[field] = raw.lower() in {"1", "true", "yes"}
        else:
            values[field] = raw
    if not values.get("android_sdk_root"):
        sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
        if sdk:
            values["android_sdk_root"] = sdk
    values.update(overrides)
    return Settings.model_validate(values)
