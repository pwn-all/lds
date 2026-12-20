"""Parse JSON / YAML / TOML / CSV config files into plain data. Nothing in them is executed."""

from __future__ import annotations

import csv
import io
import json
import tomllib
from typing import Any

import yaml
from pydantic import ValidationError

from lds.core.errors import LdsError
from lds.schemas.profile import ProfileCreate
from lds.services.chrome_ranges import CH_GREASE_BRAND

MAX_CONFIG_BYTES = 2 * 1024 * 1024
_PROFILE_ALIASES = {"device_template": "template_id", "group": "group_name", "browser_build": "browser_build_id"}
_IGNORED = {"schema_version", "offline_control_plane", "auto_restore_snapshot", "id", "kind"}


def detect_format(filename: str) -> str:
    name = filename.lower()
    for ext, fmt in ((".json", "json"), (".yaml", "yaml"), (".yml", "yaml"), (".toml", "toml"), (".csv", "csv")):
        if name.endswith(ext):
            return fmt
    raise LdsError("unknown_format", f"cannot tell the format of {filename!r} (json, yaml, toml, csv)")


def parse_text(text: str | bytes, fmt: str) -> Any:
    if isinstance(text, bytes):
        if len(text) > MAX_CONFIG_BYTES:
            raise LdsError("too_large", "config files are limited to 2 MiB", status=413)
        try:
            text = text.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise LdsError("bad_encoding", "config files must be UTF-8") from e
    if len(text) > MAX_CONFIG_BYTES:
        raise LdsError("too_large", "config files are limited to 2 MiB", status=413)
    try:
        if fmt == "json":
            return json.loads(text)
        if fmt == "yaml":
            # safe_load builds only plain types: no Python objects, no code.
            return yaml.safe_load(text)
        if fmt == "toml":
            return tomllib.loads(text)
        if fmt == "csv":
            return list(csv.DictReader(io.StringIO(text)))
    except (ValueError, yaml.YAMLError, csv.Error) as e:
        raise LdsError("parse_error", f"cannot parse {fmt}: {e}") from e
    raise LdsError("unknown_format", fmt)


def upgrade_environment(env: Any) -> Any:
    """An environment an older LDS wrote (a profile package, a template in one) in the current form.
    Those always carry webgpu_adapter_masked, which no longer exists; they get what migrations 0003, 0004, 0006 and 0009
    gave stored profiles (stored data is migrated, in files too). Any other document is
    the user's current choice and stays as written."""
    if not isinstance(env, dict) or "webgpu_adapter_masked" not in env:
        return env
    env = {k: v for k, v in env.items() if k != "webgpu_adapter_masked"}
    if env.get("webrtc_policy") in ("off", "default_public_interface_only", "disable_non_proxied_udp"):  # 0003, 0009
        env["webrtc_policy"] = "auto"
    if env.get("quic") is False:
        del env["quic"]
    if env.get("webgl", "gpu") == "gpu":  # 0004
        env["webgl"] = "auto"
    if isinstance(env.get("webgl_identity"), dict):
        env["webgl_identity"] = {k: v for k, v in env["webgl_identity"].items() if k != "masked_style"}
    ch = env.get("client_hints")
    keys = ("brands", "full_version_list")
    if isinstance(ch, dict) and not all(ch.get(k) == [] for k in keys):  # 0006: lists LDS wrote are the build's
        ch = env["client_hints"] = dict(ch)
        for k in keys:
            if isinstance(ch.get(k), list) and all(
                isinstance(b, dict) and (b.get("brand") == "Chromium" or CH_GREASE_BRAND.match(str(b.get("brand"))))
                for b in ch[k]
            ):
                del ch[k]
    return env


def upgrade_lab_settings(cfg: Any) -> Any:
    """A Device Lab profile's configuration_settings an earlier LDS exported, without the removed
    webgl.webgpu_adapter_masked (migration 0004: masked reports the bucket's adapter info)."""
    if isinstance(cfg, dict) and isinstance(cfg.get("webgl"), dict) and "webgpu_adapter_masked" in cfg["webgl"]:
        cfg = {**cfg, "webgl": {k: v for k, v in cfg["webgl"].items() if k != "webgpu_adapter_masked"}}
    return cfg


def _normalize_profile(doc: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in doc.items():
        if key in _IGNORED:
            continue
        key = _PROFILE_ALIASES.get(key, key)
        if key == "storage_mode":
            continue  # every LDS profile has isolated storage; kept for compatibility with the TZ example
        if key == "runtime" and value == "chromium_mobile_emulation":
            value = "chromium_mobile"
        if key == "environment":
            value = upgrade_environment(value)
        out[key] = value
    return out


def profile_from_doc(doc: Any) -> ProfileCreate:
    if not isinstance(doc, dict):
        raise LdsError("bad_profile", "a profile config must be a mapping")
    raw_version = doc.get("schema_version", 1)
    try:
        version = int(raw_version) if not isinstance(raw_version, bool) else -1
    except (TypeError, ValueError) as e:
        raise LdsError("schema_version", f"unsupported profile schema_version {raw_version!r}") from e
    if version != 1:
        raise LdsError("schema_version", f"unsupported profile schema_version {raw_version!r}")
    try:
        return ProfileCreate.model_validate(_normalize_profile(doc))
    except ValidationError as e:
        raise LdsError(
            "invalid_profile",
            "invalid profile config",
            status=422,
            details=e.errors(include_url=False, include_context=False),
        ) from e


_CSV_LIST_FIELDS = {"tags", "start_urls", "languages"}
_CSV_ENV_FIELDS = {"user_agent", "timezone", "locale", "languages", "platform", "noise"}  # seeds: drawn per row


def profiles_from_csv(rows: list[dict[str, str]]) -> tuple[list[tuple[int, ProfileCreate]], list[dict[str, Any]]]:
    """CSV bulk import: returns (row number, profile) pairs and per-row errors."""
    ok, errors = [], []
    for n, row in enumerate(rows, start=2):  # row 1 is the header
        doc: dict[str, Any] = {}
        env: dict[str, Any] = {}
        for key, raw in row.items():
            if key is None or raw is None or raw == "":
                continue
            key = key.strip()
            value: Any = [v.strip() for v in raw.split(";") if v.strip()] if key in _CSV_LIST_FIELDS else raw.strip()
            if key in _CSV_ENV_FIELDS:
                env[key] = value
            else:
                doc[key] = value
        if env:
            doc["environment"] = env
        try:
            ok.append((n, profile_from_doc(doc)))
        except LdsError as e:
            errors.append({"row": n, "code": e.code, "message": e.message, "details": e.details})
    return ok, errors
