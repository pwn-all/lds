import asyncio
import sqlite3

from tests.conftest import ADMIN


async def test_workspace_members_can_edit_shared_notes_with_revocable_access(api, anon, container):
    credentials = {"username": "qa-colleague", "password": "a local test password"}
    assert (await api.post("/auth/members", json=credentials)).json()["code"] == "setup_required"
    owner = await container.auth.setup(container.setup_token, *ADMIN)
    profile = (await api.post("/profiles", json={
        "name": "Shared QA", "notes": "Before", "environment": {"timezone": "Europe/Paris"},
    })).json()
    archived = (await api.post("/profiles", json={"name": "Archived"})).json()
    assert (await api.post(f"/profiles/{archived['id']}/archive")).status_code == 200
    assert (await anon.get("/workspace/profiles")).status_code == 401

    added = await api.post("/auth/members", json=credentials)
    assert added.status_code == 201, added.text
    member = added.json()
    assert set(member) == {"id", "username"}
    assert (await api.post("/auth/members", json=credentials)).status_code == 409
    assert (await api.get("/auth/members")).json() == [member]
    assert (await api.delete(f"/auth/members/{owner.id}")).status_code == 404

    login = await anon.post("/auth/login", json=credentials)
    assert login.status_code == 200 and login.json()["role"] == "member", login.text
    assert (await anon.get("/auth/status")).json()["role"] == "member"
    writable = {"X-CSRF-Token": login.json()["csrf_token"], "Origin": "http://127.0.0.1:8765"}
    assert (await anon.get("/profiles")).status_code == 403
    assert (await anon.post("/auth/tokens", json={"name": "full"}, headers=writable)).status_code == 403
    assert (await anon.post("/auth/members", json=credentials, headers=writable)).status_code == 403
    assert (await anon.get("/exports")).status_code == 403

    shared = (await anon.get("/workspace/profiles")).json()
    assert shared["total"] == 1, shared
    card = shared["items"][0]
    assert card["id"] == profile["id"]
    assert set(card) == {"id", "name", "group_name", "description", "notes", "tags", "updated_at"}
    path = f"/workspace/profiles/{card['id']}"
    update = {"notes": "Reviewed", "updated_at": card["updated_at"]}
    assert (await anon.patch(path, json=update)).status_code == 403
    assert (await anon.patch(path, json={**update, "name": "Renamed"}, headers=writable)).status_code == 422
    saved = await anon.patch(path, json=update, headers=writable)
    assert saved.status_code == 200 and saved.json()["notes"] == "Reviewed", saved.text
    stale = await anon.patch(path, json={**update, "notes": "Overwrite"}, headers=writable)
    assert stale.status_code == 409, stale.text
    assert (await api.get(f"/profiles/{card['id']}")).json()["notes"] == "Reviewed"

    revision = {"updated_at": saved.json()["updated_at"]}
    simultaneous = await asyncio.gather(
        anon.patch(path, json={**revision, "notes": "First edit"}, headers=writable),
        anon.patch(path, json={**revision, "notes": "Second edit"}, headers=writable),
    )
    assert sorted(response.status_code for response in simultaneous) == [200, 409]

    assert (await api.delete(f"/auth/members/{member['id']}")).status_code == 200
    assert (await anon.get("/workspace/profiles")).status_code == 401
    assert (await anon.post("/auth/login", json=credentials)).status_code == 401


def test_migration_preserves_the_existing_owner(tmp_path):
    from alembic import command
    from alembic.config import Config

    from lds.models.db import MIGRATIONS_DIR

    db = tmp_path / "workspace.db"
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    command.upgrade(cfg, "0011")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at) VALUES ('id', 'owner', 'hash', CURRENT_TIMESTAMP)"
        )
    command.upgrade(cfg, "head")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT id, username, password_hash, role FROM users").fetchall() == [
            ("id", "owner", "hash", "owner"),
        ]
