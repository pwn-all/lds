"""Device template library: builtin YAML templates plus user-imported ones."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlalchemy import select

from lds.core.errors import Conflict, LdsError, NotFound
from lds.models.db import Database
from lds.models.orm import DeviceTemplate
from lds.schemas.template import DeviceTemplateDoc

BUILTIN_DIR = Path(__file__).resolve().parents[1] / "data" / "templates"
if not BUILTIN_DIR.is_dir():  # source checkout
    BUILTIN_DIR = Path(__file__).resolve().parents[3] / "config" / "templates"

BACKEND_LABEL = {
    "chromium_desktop": "Chromium (desktop)",
    "chromium_mobile_emulation": "Chromium mobile emulation (DevTools)",
    "android_avd": "Android Emulator (AVD)",
}


def parse_template(text: str, filename: str = "") -> DeviceTemplateDoc:
    try:
        data = json.loads(text) if filename.endswith(".json") else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as e:
        raise LdsError("bad_template", f"cannot parse template {filename}: {e}") from e
    try:
        return DeviceTemplateDoc.model_validate(data)
    except ValidationError as e:
        raise LdsError(
            "bad_template", f"invalid template {filename}", details=e.errors(include_url=False, include_context=False)
        ) from e


class TemplateService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def load_builtin(self, directory: Path = BUILTIN_DIR) -> int:
        n = 0
        async with self.db.session() as s:
            for path in sorted(directory.glob("*.y*ml")):
                doc = parse_template(path.read_text(encoding="utf-8"), path.name)
                row = await s.get(DeviceTemplate, doc.id)
                if row is None:
                    row = DeviceTemplate(id=doc.id)
                    s.add(row)
                elif not row.builtin:
                    continue  # a user template with this id wins
                self._fill(row, doc, builtin=True)
                n += 1
            await s.commit()
        return n

    @staticmethod
    def _fill(row: DeviceTemplate, doc: DeviceTemplateDoc, *, builtin: bool) -> None:
        row.schema_version = doc.schema_version
        row.name = doc.name
        row.kind = doc.kind
        row.backend = doc.backend
        row.os = doc.os
        row.builtin = builtin
        row.data = doc.model_dump(mode="json", exclude_none=True)
        row.validation_state = "valid"
        row.compatibility = {
            "backend_label": BACKEND_LABEL[doc.backend],
            "compatibility_preset": doc.compatibility_preset,
        }

    async def list(self) -> builtins.list[DeviceTemplate]:
        async with self.db.session() as s:
            return list(
                (
                    await s.scalars(select(DeviceTemplate).order_by(DeviceTemplate.builtin.desc(), DeviceTemplate.name))
                ).all()
            )

    async def get(self, template_id: str) -> DeviceTemplate:
        async with self.db.session() as s:
            row = await s.get(DeviceTemplate, template_id)
        if row is None:
            raise NotFound("template", template_id)
        return row

    async def doc(self, template_id: str) -> DeviceTemplateDoc:
        return DeviceTemplateDoc.model_validate((await self.get(template_id)).data)

    async def save(self, doc: DeviceTemplateDoc, *, replace: bool = False) -> DeviceTemplate:
        async with self.db.session() as s:
            row = await s.get(DeviceTemplate, doc.id)
            if row is not None and row.builtin:
                raise Conflict(f"template {doc.id} is builtin", hint="import it under another id")
            if row is not None and not replace:
                raise Conflict(f"template {doc.id} exists")
            if row is None:
                row = DeviceTemplate(id=doc.id)
                s.add(row)
            self._fill(row, doc, builtin=False)
            await s.commit()
        return row

    async def delete(self, template_id: str) -> None:
        async with self.db.session() as s:
            row = await s.get(DeviceTemplate, template_id)
            if row is None:
                raise NotFound("template", template_id)
            if row.builtin:
                raise Conflict("builtin templates cannot be deleted")
            await s.delete(row)
            await s.commit()

    @staticmethod
    def as_dict(row: DeviceTemplate) -> dict[str, Any]:
        return {
            "id": row.id,
            "name": row.name,
            "kind": row.kind,
            "backend": row.backend,
            "os": row.os,
            "builtin": row.builtin,
            "schema_version": row.schema_version,
            "data": row.data,
            "validation_state": row.validation_state,
            "compatibility": row.compatibility,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
