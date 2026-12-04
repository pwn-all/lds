"""Diagnostics endpoints (Settings → Diagnostics): stored in the settings table, config.toml/env as defaults."""

from __future__ import annotations

from typing import Any

from lds.models.orm import Setting
from lds.schemas.network import DiagnosticsSettings

KEY = "diagnostics"


def _defaults(c: Any) -> DiagnosticsSettings:
    s = c.settings
    return DiagnosticsSettings(
        ip_echo_url=s.diag_ip_echo_url,
        ip_echo_field=s.diag_ip_echo_field,
        geoip_db=s.diag_geoip_db,
        geoip_asn_db=s.diag_geoip_asn_db,
        geo_url=s.diag_geo_url,
        ping_url=s.diag_ping_url,
        stun_server=s.diag_stun_server,
        quic_probe=s.diag_quic_probe,
        ip6_echo_url=s.diag_ip6_echo_url,
        dns_beacon_url=s.diag_dns_beacon_url,
        tls_echo_url=s.diag_tls_echo_url,
    )


async def load(c: Any) -> DiagnosticsSettings:
    async with c.db.session() as s:
        row = await s.get(Setting, KEY)
    base = _defaults(c)
    return DiagnosticsSettings.model_validate({**base.model_dump(), **row.value}) if row else base


async def save(c: Any, body: DiagnosticsSettings) -> DiagnosticsSettings:
    async with c.db.session() as s:
        row = await s.get(Setting, KEY)
        if row is None:
            s.add(Setting(key=KEY, value=body.model_dump()))
        else:
            row.value = body.model_dump()
        await s.commit()
    return body
