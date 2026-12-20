"""Secret store: backend choice (keyring for new installations), master.key passphrase, file encryption."""

import subprocess
import sys

import pytest

from lds.cli.main import main
from lds.core.config import Settings
from lds.core.container import Container
from lds.core.errors import LdsError
from lds.core.paths import lock_data_dir, others_may_open
from lds.security import secrets as sec
from lds.security.crypto import FILE_MAGIC, decrypt_file, encrypt_file


def test_auto_backend_keeps_existing_stores_and_prefers_a_usable_keyring(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "usable_keyring", lambda: "keyring.backends.SecretService.Keyring")
    assert sec.choose_backend(tmp_path)[0] == "keyring"  # new installation
    assert sec.choose_backend(tmp_path, "file")[0] == "file"  # explicit setting wins
    (tmp_path / "master.key").write_bytes(b"k" * 32)
    assert sec.choose_backend(tmp_path) == ("file", "master.key exists (kept, no migration)")
    monkeypatch.setattr(sec, "usable_keyring", lambda: None)
    other = tmp_path / "other"
    other.mkdir()
    assert sec.choose_backend(other)[0] == "file"
    import sqlite3

    with sqlite3.connect(other / "lds.db") as con:  # secrets already in the keyring: no switch when it is absent
        con.execute("CREATE TABLE secrets (id TEXT, backend TEXT)")
        con.execute("INSERT INTO secrets VALUES ('x', 'keyring')")
    assert sec.choose_backend(other) == ("keyring", "secrets are already in the OS keyring")


def test_usable_keyring_rejects_fail_and_plaintext_backends(monkeypatch):
    keyring = pytest.importorskip("keyring")  # optional extra; without it usable_keyring() is None

    class Fake:
        def __init__(self, priority):
            self.priority = priority

    class Chainer:
        backends = (Fake(0.5), Fake(0.6))  # e.g. keyrings.alt plaintext files only

    monkeypatch.setattr(keyring, "get_keyring", lambda: Fake(0))
    assert sec.usable_keyring() is None
    monkeypatch.setattr(keyring, "get_keyring", lambda: Chainer())
    assert sec.usable_keyring() is None
    monkeypatch.setattr(keyring, "get_keyring", lambda: Fake(5))
    assert sec.usable_keyring().endswith("Fake")


async def test_master_key_passphrase_wraps_the_same_key(tmp_path):
    settings = Settings(data_dir=tmp_path / "d", port=8765, secrets_backend="file")
    c = Container(settings)
    await c.start()
    secret = await c.secrets.create("proxy", "password", "s3cret-value")
    await c.stop()
    key_path = settings.data_dir / "master.key"
    raw = key_path.read_bytes()
    sec.write_master_key(key_path, raw, "a long passphrase")
    assert sec.master_key_wrapped(key_path) and raw not in key_path.read_bytes()
    assert others_may_open(key_path) is None

    locked = Container(settings)
    with pytest.raises(LdsError) as e:
        await locked.start()  # a wrapped key without its passphrase stops the server from starting
    assert e.value.code == "secrets_locked"
    await locked.stop()
    with pytest.raises(LdsError) as e:
        Container(settings).secrets.unlock("wrong passphrase")
    assert e.value.code == "bad_passphrase"

    c = Container(settings)
    c.secrets.unlock("a long passphrase")
    await c.start()
    try:
        assert await c.secrets.get_value(secret.id) == "s3cret-value"
        d = c.secrets.describe()
        assert d["backend"] == "file" and d["status"] == "ok" and "passphrase" in d["protection"]
    finally:
        await c.stop()


async def test_passphrase_given_before_the_first_secret_wraps_the_new_master_key(tmp_path):
    settings = Settings(data_dir=tmp_path / "d", port=8765, secrets_backend="file")
    c = Container(settings)
    c.secrets.unlock("a long passphrase")  # `lds serve` with master_key_passphrase_file on a fresh install
    await c.start()
    try:
        secret = await c.secrets.create("proxy", "password", "s3cret-value")
    finally:
        await c.stop()
    key_path = settings.data_dir / "master.key"
    assert sec.master_key_wrapped(key_path) and others_may_open(key_path) is None
    with pytest.raises(LdsError) as e:
        sec.read_master_key(key_path, None)
    assert e.value.code == "secrets_locked"
    c = Container(settings)
    c.secrets.unlock("a long passphrase")
    await c.start()
    try:
        assert await c.secrets.get_value(secret.id) == "s3cret-value"
    finally:
        await c.stop()


async def test_a_locked_or_missing_keyring_never_stops_the_server(tmp_path, monkeypatch):
    pytest.importorskip("keyring")
    from keyring.backend import KeyringBackend
    from keyring.errors import KeyringLocked

    store: dict[tuple[str, str], str] = {}

    class Good(KeyringBackend):
        priority = 5  # type: ignore[assignment]

        def set_password(self, service, username, password):
            store[service, username] = password

        def get_password(self, service, username):
            return store.get((service, username))

        def delete_password(self, service, username):
            store.pop((service, username), None)

    class Locked(Good):
        def get_password(self, service, username):
            raise KeyringLocked("collection is locked")

        def delete_password(self, service, username):
            raise KeyringLocked("collection is locked")

    settings = Settings(data_dir=tmp_path / "d", port=8765, secrets_backend="keyring")
    monkeypatch.setattr("keyring.core._keyring_backend", Good())
    c = Container(settings)
    await c.start()
    secret = await c.secrets.create("proxy", "password", "s3cret-value")
    await c.stop()
    assert store and not (settings.data_dir / "master.key").exists()

    monkeypatch.setattr("keyring.core._keyring_backend", Locked())  # e.g. GNOME autologin, `lds serve` over SSH
    c = Container(settings)
    await c.start()  # preload_redaction skips what the keyring cannot give
    try:
        with pytest.raises(LdsError) as e:
            await c.secrets.get_value(secret.id)
        assert e.value.code == "keyring_unavailable" and e.value.status == 503
        d = c.secrets.describe()
        assert d["status"] == "failed" and "KeyringLocked" in d["protection"]
        with pytest.raises(LdsError) as e:
            await c.secrets.delete(secret.id)
        assert e.value.code == "keyring_unavailable"
        assert [s.id for s in await c.secrets.list()] == [secret.id]  # the row stays with its keyring entry

        monkeypatch.setattr("keyring.core._keyring_backend", Good())  # unlocked again
        assert await c.secrets.get_value(secret.id) == "s3cret-value"
        assert c.secrets.describe()["status"] == "ok"
    finally:
        await c.stop()


async def test_an_update_keeps_a_secret_in_its_own_store_after_the_backend_setting_changes(tmp_path, monkeypatch):
    pytest.importorskip("keyring")
    from keyring.backend import KeyringBackend

    store: dict[tuple[str, str], str] = {}

    class Dict(KeyringBackend):
        priority = 5  # type: ignore[assignment]

        def set_password(self, service, username, password):
            store[service, username] = password

        def get_password(self, service, username):
            return store.get((service, username))

        def delete_password(self, service, username):
            store.pop((service, username), None)

    monkeypatch.setattr("keyring.core._keyring_backend", Dict())
    ids = {}
    for backend, other in (("file", "keyring"), ("keyring", "file")):
        c = Container(Settings(data_dir=tmp_path / "d", port=8765, secrets_backend=backend, gpu_probe=False))
        await c.start()
        ids[backend] = (await c.secrets.create(backend, "password", f"old-{backend}")).id
        await c.stop()
        c = Container(Settings(data_dir=tmp_path / "d", port=8765, secrets_backend=other))  # LDS_SECRETS_BACKEND
        await c.start()
        try:
            await c.secrets.update(ids[backend], f"new-{backend}")
            assert await c.secrets.get_value(ids[backend]) == f"new-{backend}"
        finally:
            await c.stop()
    assert list(store.values()) == ["new-keyring"]  # the file secret never went to the keyring


def test_cli_sets_changes_and_removes_the_passphrase(tmp_path, monkeypatch):
    data = tmp_path / "d"
    data.mkdir(mode=0o700)
    key_path = data / "master.key"
    key_path.write_bytes(b"K" * 32)
    key_path.chmod(0o600)
    monkeypatch.setenv("LDS_SECRETS_BACKEND", "file")
    answers = iter(["first passphrase", "first passphrase"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": next(answers))
    assert main(["--data-dir", str(data), "secrets", "passphrase"]) == 0
    assert sec.read_master_key(key_path, "first passphrase") == b"K" * 32

    monkeypatch.setenv("LDS_MASTER_KEY_PASSPHRASE", "first passphrase")  # current one from the environment
    answers = iter(["second passphrase", "typo"])
    with pytest.raises(SystemExit, match="do not match"):
        main(["--data-dir", str(data), "secrets", "passphrase"])
    assert sec.read_master_key(key_path, "first passphrase") == b"K" * 32

    monkeypatch.setenv("LDS_MASTER_KEY_PASSPHRASE", "first passphrase")
    assert main(["--data-dir", str(data), "secrets", "passphrase", "--remove"]) == 0
    assert key_path.read_bytes() == b"K" * 32

    fd = lock_data_dir(data)  # a running server holds the data directory
    try:
        with pytest.raises(SystemExit, match="stop the LDS server"):
            main(["--data-dir", str(data), "secrets", "passphrase"])
    finally:
        import os

        os.close(fd)


def readable_by_others(f, others: bool) -> None:
    if sys.platform == "win32":  # no modes: an entry of Users in its DACL
        grant = ["/grant", "*S-1-5-32-545:R"] if others else ["/remove:g", "*S-1-5-32-545"]
        subprocess.run(["icacls", str(f), *grant], check=True, capture_output=True)
    else:
        f.chmod(0o644 if others else 0o600)


def test_passphrase_file_must_be_private(tmp_path, monkeypatch):
    monkeypatch.delenv("LDS_MASTER_KEY_PASSPHRASE", raising=False)
    f = tmp_path / "pw"
    f.write_text("from a file\n")
    readable_by_others(f, True)
    with pytest.raises(LdsError) as e:
        sec.master_key_passphrase(f)
    assert e.value.code == "unsafe_key"
    readable_by_others(f, False)
    assert sec.master_key_passphrase(f) == "from a file"
    monkeypatch.setenv("LDS_MASTER_KEY_PASSPHRASE", "from env")
    assert sec.master_key_passphrase(f) == "from env"
    import os

    assert "LDS_MASTER_KEY_PASSPHRASE" not in os.environ  # runtimes and browsers do not inherit it


def test_file_encryption_roundtrip_wrong_passphrase_and_tampering(tmp_path):
    src = tmp_path / "plain"
    src.write_bytes(b"cookie-marker " * 200_000)  # several 1 MiB chunks
    enc, out = tmp_path / "enc", tmp_path / "out"
    encrypt_file(src, enc, "a long passphrase")
    blob = enc.read_bytes()
    assert blob.startswith(FILE_MAGIC) and b"cookie-marker" not in blob
    decrypt_file(enc, out, "a long passphrase")
    assert out.read_bytes() == src.read_bytes()
    out.unlink()
    with pytest.raises(LdsError) as e:
        decrypt_file(enc, out, "wrong passphrase")
    assert e.value.code == "bad_passphrase" and not out.exists()
    enc.write_bytes(blob[:-100] + bytes(100))
    with pytest.raises(LdsError) as e:
        decrypt_file(enc, out, "a long passphrase")
    assert e.value.code == "bad_passphrase" and not out.exists()
    with pytest.raises(LdsError) as e:
        decrypt_file(src, out, "a long passphrase")
    assert e.value.code == "bad_encrypted_file"
    with pytest.raises(LdsError) as e:
        encrypt_file(src, enc, "short")
    assert e.value.code == "weak_passphrase"


async def test_secret_manager_rejects_empty_update_and_truncated_ciphertext(tmp_path):
    from lds.models.orm import Secret

    c = Container(Settings(data_dir=tmp_path / "d", port=8765, secrets_backend="file", gpu_probe=False))
    await c.start()
    try:
        secret = await c.secrets.create("p", "password", "initial")
        with pytest.raises(LdsError) as e:
            await c.secrets.update(secret.id, "")
        assert e.value.code == "empty_secret"
        assert await c.secrets.get_value(secret.id) == "initial"

        for bad in (b"", b"short", b"x" * 27):
            async with c.db.session() as s:
                row = await s.get(Secret, secret.id)
                assert row is not None
                row.ciphertext = bad
                await s.commit()
            with pytest.raises(LdsError) as e:
                await c.secrets.get_value(secret.id)
            assert e.value.code == "secret_corrupt"
    finally:
        await c.stop()
