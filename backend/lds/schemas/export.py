"""Write the JSON Schemas of LDS documents to the repository's config/schemas (python -m lds.schemas.export [DIR])."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from lds.devicelab.schemas import DeviceSnapshotDoc, ExportDoc
from lds.schemas.camera import CameraBody
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.network import NetworkBody
from lds.schemas.profile import ProfileCreate
from lds.schemas.template import DeviceTemplateDoc

MODELS: dict[str, type[BaseModel]] = {
    "profile.schema.json": ProfileCreate,
    "browser-environment.schema.json": BrowserEnvironmentConfig,
    "network.schema.json": NetworkBody,
    "camera.schema.json": CameraBody,
    "device-template.schema.json": DeviceTemplateDoc,
    "device-snapshot.schema.json": DeviceSnapshotDoc,
    "device-lab-export.schema.json": ExportDoc,
}


def schemas() -> dict[str, dict[str, Any]]:
    out = {}
    for name, model in MODELS.items():
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        schema["$id"] = f"https://local-device-studio.invalid/schemas/{name}"
        out[name] = schema
    return out


# The repository's config/schemas, whatever the working directory: a relative default once left a stale copy in
# backend/config/schemas. tests/unit/test_schemas_states.py compares this directory with the models.
DEFAULT_DIR = Path(__file__).resolve().parents[3] / "config" / "schemas"


def main(argv: list[str] | None = None) -> int:
    target = Path((argv or sys.argv[1:] or [str(DEFAULT_DIR)])[0])
    target.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas().items():
        (target / name).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(MODELS)} schemas to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
