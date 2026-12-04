"""Settings → Network: fallback resolvers for STUN names and the tracker block lists the profile gateways use.

Block lists are imported as files (nothing is downloaded): each is stored normalized, one domain per line, in
<data_dir>/blocklists/<id>.txt; the settings table keeps their names and sizes.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lds.core.errors import LdsError, NotFound
from lds.core.paths import ensure_private_dir
from lds.models.db import Database
from lds.models.orm import Setting
from lds.network import blocklist
from lds.schemas.network import NetworkSettings

KEY, LISTS_KEY = "network", "blocklists"
MAX_LIST_FILE = 32 * 1024 * 1024
MAX_DOMAINS = 500_000  # over all lists: every running profile's gateway holds them in memory (~50 MB at the limit)


async def _get(db: Database, key: str) -> dict[str, Any] | None:
    async with db.session() as s:
        row = await s.get(Setting, key)
    return dict(row.value) if row else None


async def _put(db: Database, key: str, value: dict[str, Any]) -> None:
    async with db.session() as s:
        row = await s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=value))
        else:
            row.value = value
        await s.commit()


async def load(db: Database) -> NetworkSettings:
    return NetworkSettings.model_validate(await _get(db, KEY) or {})


async def save(db: Database, body: NetworkSettings) -> NetworkSettings:
    await _put(db, KEY, body.model_dump())
    return body


def _dir(data_dir: Path) -> Path:
    return ensure_private_dir(data_dir / "blocklists")


async def blocklists(db: Database) -> list[dict[str, Any]]:
    return list((await _get(db, LISTS_KEY) or {}).get("lists", []))


async def blocklist_paths(db: Database, data_dir: Path) -> list[str]:
    return [str(data_dir / "blocklists" / f"{b['id']}.txt") for b in await blocklists(db)]


async def import_blocklist(
    db: Database, data_dir: Path, filename: str, data: bytes, name: str | None
) -> dict[str, Any]:
    if len(data) > MAX_LIST_FILE:
        raise LdsError("too_large", "block lists are limited to 32 MiB", status=413)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise LdsError("bad_encoding", "a block list must be UTF-8 text") from e
    domains, skipped = await asyncio.to_thread(blocklist.parse, text)  # seconds for a large list
    if not domains:
        raise LdsError(
            "empty_blocklist",
            f"{filename}: no domain found",
            status=422,
            hint="use a hosts file (0.0.0.0 domain) or a plain list with one domain per line",
        )
    lists = await blocklists(db)
    if sum(b["domains"] for b in lists) + len(domains) > MAX_DOMAINS:
        raise LdsError("too_many_domains", f"block lists are limited to {MAX_DOMAINS} domains in all", status=413)
    item = {
        "id": secrets.token_hex(8),
        "name": (name or Path(filename).stem or "block list")[:128],
        "filename": Path(filename).name[:255],
        "domains": len(domains),
        "skipped_lines": skipped,
        "imported_at": datetime.now(UTC).isoformat(),
    }
    path = _dir(data_dir) / f"{item['id']}.txt"
    path.write_text("\n".join(sorted(domains)) + "\n", encoding="utf-8")
    await _put(db, LISTS_KEY, {"lists": [*lists, item]})
    return item


async def delete_blocklist(db: Database, data_dir: Path, list_id: str) -> None:
    lists = await blocklists(db)
    if not any(b["id"] == list_id for b in lists):
        raise NotFound("block list", list_id)
    await _put(db, LISTS_KEY, {"lists": [b for b in lists if b["id"] != list_id]})
    (data_dir / "blocklists" / f"{list_id}.txt").unlink(missing_ok=True)
