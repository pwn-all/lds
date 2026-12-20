"""SecretManager: configs hold `secret:<uuid>` references, values live here."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from lds.core.errors import LdsError, NotFound
from lds.core.logging import redactor
from lds.core.paths import others_may_open
from lds.models.db import Database
from lds.models.orm import Secret, new_id
from lds.security.crypto import decrypt_with_passphrase, dumps_bundle, encrypt_with_passphrase

SECRET_KINDS = frozenset(
    {"password", "private_key", "passphrase", "wg_private_key", "wg_preshared_key", "openvpn_key", "token"}
)
REF_PREFIX = "secret:"
_KEYRING_SERVICE = "local-device-studio"


def is_ref(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(REF_PREFIX)


def ref_id(value: str) -> str:
    return value.removeprefix(REF_PREFIX)


def usable_keyring() -> str | None:
    """Name of a recommended OS keyring (Secret Service, KWallet, Keychain, Credential Locker), else None:
    the package is missing, nothing answers on D-Bus, or only plaintext/fail backends exist."""
    try:
        import keyring

        kr = keyring.get_keyring()
        best = max(getattr(kr, "backends", [kr]), key=lambda b: b.priority, default=None)
        return f"{type(best).__module__}.{type(best).__name__}" if best is not None and best.priority >= 1 else None
    except Exception:  # noqa: BLE001 - an unusable or misconfigured keyring is "no keyring", not a failed start
        return None


def keyring_in_use(db_path: Path) -> bool:
    """Whether secrets are already stored in the OS keyring (read straight from SQLite: also for `lds doctor`)."""
    if not db_path.is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as con:
            return con.execute("SELECT 1 FROM secrets WHERE backend = 'keyring' LIMIT 1").fetchone() is not None
    except sqlite3.Error:  # no secrets table yet
        return False


def choose_backend(data_dir: Path, configured: str = "auto") -> tuple[str, str]:
    """(backend, reason). auto keeps what an installation already uses (no silent migration): an existing
    master.key, or secrets in the keyring; otherwise the OS keyring when one is usable."""
    if configured in {"file", "keyring"}:
        return configured, f"secrets_backend = {configured}"
    if (data_dir / "master.key").exists():
        return "file", "master.key exists (kept, no migration)"
    if keyring_in_use(data_dir / "lds.db"):
        return "keyring", "secrets are already in the OS keyring"
    name = usable_keyring()
    return ("keyring", f"OS keyring available ({name})") if name else ("file", "no usable OS keyring")


def master_key_wrapped(path: Path) -> bool:
    return path.is_file() and path.stat().st_size != 32


def read_master_key(path: Path, passphrase: str | None) -> bytes:
    """32 raw bytes, or the key wrapped with a passphrase (scrypt + AES-256-GCM, as secrets.enc)."""
    if why := others_may_open(path):
        raise LdsError("unsafe_key", f"{path} must not be readable by others ({why})")
    data = path.read_bytes()
    if len(data) == 32:
        return data
    if passphrase is None:
        raise LdsError(
            "secrets_locked",
            f"{path} is protected by a passphrase",
            hint="set LDS_MASTER_KEY_PASSPHRASE or master_key_passphrase_file, or start `lds serve` in a terminal",
        )
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise LdsError("secret_corrupt", f"{path} is neither a key nor a passphrase-wrapped key") from e
    key = decrypt_with_passphrase(doc, passphrase)
    if len(key) != 32:
        raise LdsError("secret_corrupt", f"{path} holds a key of the wrong size")
    return key


def write_master_key(path: Path, key: bytes, passphrase: str | None) -> None:
    """Replace master.key atomically: raw without a passphrase, wrapped with one."""
    data = key if passphrase is None else dumps_bundle(encrypt_with_passphrase(key, passphrase))
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def master_key_passphrase(passphrase_file: Path | None) -> str | None:
    """LDS_MASTER_KEY_PASSPHRASE (removed from the environment so that runtimes and browsers do not inherit it),
    else the first line of passphrase_file (0600 or stricter)."""
    value = os.environ.pop("LDS_MASTER_KEY_PASSPHRASE", None)
    if value or passphrase_file is None:
        return value or None
    try:
        if why := others_may_open(passphrase_file):
            raise LdsError("unsafe_key", f"{passphrase_file} must not be readable by others ({why})")
    except FileNotFoundError as e:
        raise LdsError("passphrase_file_missing", f"master_key_passphrase_file {passphrase_file} does not exist") from e
    lines = passphrase_file.read_text(encoding="utf-8").splitlines()
    return lines[0] if lines and lines[0] else None


class SecretManager:
    def __init__(self, db: Database, data_dir: Path, backend: str = "auto") -> None:
        self.db = db
        self.data_dir = data_dir
        self.key_path = data_dir / "master.key"
        self.configured = backend
        self.backend, self.reason = backend, "not decided before start"
        self.keyring_error: str | None = None  # last failed OS keyring call, for describe()
        self._aead: AESGCM | None = None
        self._passphrase: str | None = None

    def open(self) -> None:
        """At start: pick the backend and load an existing master.key (a wrapped one must be unlocked first)."""
        self.backend, self.reason = choose_backend(self.data_dir, self.configured)
        if self.key_path.exists():
            self._cipher()

    def unlock(self, passphrase: str | None) -> None:
        """Unlock an existing master.key; a key created later (first stored secret) is wrapped with it."""
        self._passphrase = passphrase
        if self.key_path.exists():
            self._aead = AESGCM(read_master_key(self.key_path, passphrase))

    def describe(self) -> dict[str, Any]:
        if self.backend == "keyring":
            name = usable_keyring()
            broken = None if name else "NOT AVAILABLE now: secrets cannot be read"
            if name and self.keyring_error:
                broken = f"{name}, last call failed: {self.keyring_error}"
            return {
                "backend": "keyring",
                "status": "failed" if broken else "ok",
                "protection": f"OS keyring ({broken or name}); {self.reason}",
            }
        wrapped = master_key_wrapped(self.key_path)
        return {
            "backend": "file",
            "status": "ok" if wrapped else "warning",
            "protection": f"AES-256-GCM with {self.key_path} (mode 0600); {self.reason}; "
            + (
                "the key is wrapped with a passphrase (scrypt)"
                if wrapped
                else "without a passphrase the key is protected only by file permissions"
            ),
            "hint": None if wrapped else "set a passphrase with `lds secrets passphrase` (server stopped)",
        }

    def _cipher(self) -> AESGCM:
        if self._aead is None:
            if self.key_path.exists():
                self._aead = AESGCM(read_master_key(self.key_path, self._passphrase))
            else:  # first stored secret; the server holds the data-dir lock, so nobody else writes it
                key = AESGCM.generate_key(bit_length=256)
                write_master_key(self.key_path, key, self._passphrase)
                self._aead = AESGCM(key)
        return self._aead

    async def _keyring(self, call: str, *args: str) -> str | None:
        """Every OS keyring call: in a thread (a locked collection may wait on an unlock prompt), and any
        failure (extra not installed, no D-Bus session, locked) is keyring_unavailable, never a crash or 500."""

        def run() -> str | None:
            import keyring
            from keyring.errors import PasswordDeleteError

            try:
                value: str | None = getattr(keyring, call)(_KEYRING_SERVICE, *args)
                return value
            except PasswordDeleteError:  # already gone; the DB row is what we remove
                return None

        try:
            value = await asyncio.to_thread(run)
        except Exception as e:
            self.keyring_error = f"{type(e).__name__}: {e}"
            raise LdsError(
                "keyring_unavailable", f"the OS keyring is not available: {self.keyring_error}", status=503
            ) from e
        self.keyring_error = None
        return value

    async def create(self, name: str, kind: str, value: str) -> Secret:
        if kind not in SECRET_KINDS:
            raise LdsError("bad_secret_kind", f"unknown secret kind {kind}")
        if not value:
            raise LdsError("empty_secret", "secret value is empty")
        secret = Secret(id=new_id(), name=name[:128], kind=kind, backend=self.backend)
        await self._store(secret, value)
        async with self.db.session() as s:
            s.add(secret)
            await s.commit()
        redactor.register(value)
        return secret

    async def _store(self, secret: Secret, value: str) -> None:
        # the secret's own store, not today's setting: an update never moves a secret (no migration);
        # no keyring: keyring_unavailable, never a silent fallback to master.key
        if secret.backend == "keyring":
            await self._keyring("set_password", secret.id, value)
            secret.ciphertext = None
        else:
            nonce = os.urandom(12)
            secret.ciphertext = nonce + self._cipher().encrypt(nonce, value.encode(), secret.id.encode())

    async def update(self, secret_id: str, value: str) -> None:
        if not value:
            raise LdsError("empty_secret", "secret value is empty")
        async with self.db.session() as s:
            secret = await s.get(Secret, secret_id)
            if secret is None:
                raise NotFound("secret", secret_id)
            await self._store(secret, value)
            await s.commit()
        redactor.register(value)

    async def get_value(self, secret_id: str) -> str:
        async with self.db.session() as s:
            secret = await s.get(Secret, secret_id)
        if secret is None:
            raise NotFound("secret", secret_id)
        if secret.backend == "keyring":
            value = await self._keyring("get_password", secret.id)
            if value is None:
                raise LdsError("secret_missing", f"secret {secret_id} is missing from the OS keyring")
        else:
            blob = secret.ciphertext or b""
            if len(blob) < 28:
                raise LdsError("secret_corrupt", f"secret {secret_id} cannot be decrypted with master.key")
            try:
                value = self._cipher().decrypt(blob[:12], blob[12:], secret.id.encode()).decode()
            except (InvalidTag, ValueError, UnicodeDecodeError) as e:
                raise LdsError("secret_corrupt", f"secret {secret_id} cannot be decrypted with master.key") from e
        redactor.register(value)
        return value

    async def resolve(self, value: Any) -> Any:
        return await self.get_value(ref_id(value)) if is_ref(value) else value

    async def delete(self, secret_id: str) -> None:
        async with self.db.session() as s:
            secret = await s.get(Secret, secret_id)
            if secret is None:
                return
            if secret.backend == "keyring":  # unavailable: 503 and the row stays, nothing is orphaned
                await self._keyring("delete_password", secret.id)
            await s.delete(secret)
            await s.commit()

    async def list(self) -> builtins.list[Secret]:
        async with self.db.session() as s:
            return list((await s.scalars(select(Secret).order_by(Secret.created_at))).all())

    async def preload_redaction(self) -> None:
        """Register all secret values with the log redactor at startup."""
        keyring_down = False
        for secret in await self.list():
            if keyring_down and secret.backend == "keyring":
                continue  # one failure (or a dismissed unlock prompt) is enough; start without them
            try:
                await self.get_value(secret.id)
            except LdsError as e:
                keyring_down = keyring_down or e.code == "keyring_unavailable"
