#!/usr/bin/env python3
"""Autogenerate an Alembic migration from the ORM models:  python scripts/new_migration.py "message" 0002"""

import sys
import tempfile
from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

with tempfile.TemporaryDirectory() as d:
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "backend" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{d}/scratch.db")
    command.upgrade(cfg, "head")
    command.revision(cfg, message=sys.argv[1], autogenerate=True, rev_id=sys.argv[2])
print("review the new file in backend/migrations/versions/ (replace custom column types with sa.DateTime)")
