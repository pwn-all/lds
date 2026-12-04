from __future__ import annotations

from typing import Any

from fastapi import APIRouter, UploadFile

from lds.api.deps import C, User
from lds.core.errors import LdsError
from lds.schemas.template import DeviceTemplateDoc
from lds.services.templates import TemplateService, parse_template

router = APIRouter(prefix="/device-templates", tags=["device-templates"])
MAX_TEMPLATE = 256 * 1024


@router.get("")
async def list_templates(c: C, _u: User) -> list[dict[str, Any]]:
    return [TemplateService.as_dict(t) for t in await c.templates.list()]


@router.get("/{template_id}")
async def get_template(template_id: str, c: C, _u: User) -> dict[str, Any]:
    return TemplateService.as_dict(await c.templates.get(template_id))


@router.post("", status_code=201)
async def create_template(doc: DeviceTemplateDoc, c: C, u: User, replace: bool = False) -> dict[str, Any]:
    row = await c.templates.save(doc, replace=replace)
    await c.audit.record("template.save", actor=u.name, target_type="template", target_id=doc.id)
    return TemplateService.as_dict(row)


@router.post("/import", status_code=201)
async def import_template(file: UploadFile, c: C, u: User, replace: bool = False) -> dict[str, Any]:
    data = await file.read(MAX_TEMPLATE + 1)
    if len(data) > MAX_TEMPLATE:
        raise LdsError("too_large", "template files are limited to 256 KiB", status=413)
    doc = parse_template(data.decode("utf-8", errors="strict"), file.filename or "template.yaml")
    row = await c.templates.save(doc, replace=replace)
    await c.audit.record("template.import", actor=u.name, target_type="template", target_id=doc.id)
    return TemplateService.as_dict(row)


@router.delete("/{template_id}")
async def delete_template(template_id: str, c: C, u: User) -> dict[str, bool]:
    await c.templates.delete(template_id)
    await c.audit.record("template.delete", actor=u.name, target_type="template", target_id=template_id)
    return {"ok": True}
