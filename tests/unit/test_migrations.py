from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy.orm import Session

from lds.models.orm import ApiToken, Base, Profile, User

ROOT = Path(__file__).resolve().parents[2]


def _alembic_cfg(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "backend" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def test_alembic_head_matches_orm_metadata(tmp_path: Path) -> None:
    db_path = tmp_path / "head.db"
    command.upgrade(_alembic_cfg(db_path), "head")
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == [], diff
    finally:
        engine.dispose()


def test_alembic_upgrade_downgrade_roundtrip_and_safety_guards(tmp_path: Path) -> None:
    db_path = tmp_path / "roundtrip.db"
    cfg = _alembic_cfg(db_path)
    command.upgrade(cfg, "head")

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with Session(engine) as s:
            s.add_all(
                [
                    User(id="u-owner", username="owner", password_hash="h1", role="owner"),
                    User(id="u-member", username="member", password_hash="h2", role="member"),
                    ApiToken(id="t-full", name="full-tok", token_hash="hash1", prefix="lds_1", scope="full"),
                    ApiToken(id="t-auto", name="auto-tok", token_hash="hash2", prefix="lds_2", scope="automation"),
                    Profile(id="p1", name="locked", data_key={"kdf": "scrypt"}),
                ]
            )
            s.commit()

        # 0012 downgrade guard: refuses while a workspace member exists
        with pytest.raises(RuntimeError, match="workspace members"):
            command.downgrade(cfg, "0011")
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM users WHERE id = 'u-member'"))
        command.downgrade(cfg, "0011")
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT id FROM users")).scalars().all() == ["u-owner"]

        # 0010 downgrade guard: drops automation tokens so they cannot become full-scope tokens
        command.downgrade(cfg, "0009")
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT id FROM api_tokens")).scalars().all() == ["t-full"]

        # 0007 downgrade guard: refuses while a password-protected profile has data_key
        with pytest.raises(RuntimeError, match="password"):
            command.downgrade(cfg, "0006")
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE profiles SET data_key = NULL WHERE id = 'p1'"))

        # Full downgrade to base and re-upgrade to head matches ORM metadata cleanly
        command.downgrade(cfg, "base")
        with engine.connect() as conn:
            tables = sa.inspect(conn).get_table_names()
            assert [t for t in tables if t != "alembic_version"] == []

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    finally:
        engine.dispose()
