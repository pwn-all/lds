"""Local authentication: one-time setup token, password sessions with CSRF, API tokens."""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from lds.core.errors import LdsError
from lds.models.db import Database
from lds.models.orm import ApiToken, AuthSession, User
from lds.security.crypto import hash_password, sha256_hex, verify_password

SESSION_COOKIE = "lds_session"
TOKEN_SCOPES = ("full", "automation")


@dataclass
class Principal:
    user_id: str | None
    name: str
    via: str  # "session" | "token"
    csrf_token: str | None = None
    scope: str = "full"  # an API token's: full, or automation (lds.api.scopes)
    role: str = "owner"


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    tmp.replace(path)


class AuthManager:
    def __init__(self, db: Database, data_dir: Path, session_ttl_hours: int = 12) -> None:
        self.db = db
        self.data_dir = data_dir
        self.ttl = timedelta(hours=session_ttl_hours)
        self.setup_token_path = data_dir / "setup-token"
        self.cli_token_path = data_dir / "cli-token"
        self._setup_lock = asyncio.Lock()
        self._failures: dict[str, tuple[int, float]] = {}

    async def has_users(self) -> bool:
        async with self.db.session() as s:
            return bool(await s.scalar(select(func.count()).select_from(User)))

    async def ensure_setup_token(self) -> str | None:
        """Before the first user exists, setup requires a token only the local file owner can read."""
        if await self.has_users():
            self.setup_token_path.unlink(missing_ok=True)
            return None
        if self.setup_token_path.exists():
            return self.setup_token_path.read_text(encoding="utf-8").strip()
        token = secrets.token_urlsafe(24)
        _write_private(self.setup_token_path, token)
        return token

    async def setup(self, setup_token: str, username: str, password: str) -> User:
        async with self._setup_lock:
            if await self.has_users():
                raise LdsError("already_set_up", "an administrator already exists", status=409)
            expected = (
                self.setup_token_path.read_text(encoding="utf-8").strip() if self.setup_token_path.exists() else ""
            )
            if not expected or not secrets.compare_digest(expected, setup_token):
                raise LdsError(
                    "bad_setup_token",
                    "setup token is wrong",
                    status=403,
                    hint=f"the token is in {self.setup_token_path} and in the server log",
                )
            self._check_password_policy(password)
            user = User(username=username, password_hash=hash_password(password))
            async with self.db.session() as s:
                s.add(user)
                await s.commit()
            self.setup_token_path.unlink(missing_ok=True)
            return user

    @staticmethod
    def _check_password_policy(password: str) -> None:
        if len(password) < 10:
            raise LdsError("weak_password", "password must have at least 10 characters")

    async def list_members(self) -> list[User]:
        async with self.db.session() as s:
            return list((await s.scalars(select(User).where(User.role == "member").order_by(User.username))).all())

    async def create_member(self, username: str, password: str) -> User:
        self._check_password_policy(password)
        user = User(username=username, password_hash=hash_password(password), role="member")
        async with self.db.session() as s:
            if await s.scalar(select(User.id).where(User.role == "owner").limit(1)) is None:
                raise LdsError("setup_required", "set up the workspace owner first", status=409)
            s.add(user)
            try:
                await s.commit()
            except IntegrityError as e:
                raise LdsError("username_taken", "this username already exists", status=409) from e
        return user

    async def remove_member(self, user_id: str) -> None:
        async with self.db.session() as s:
            removed = await s.scalar(delete(User).where(User.id == user_id, User.role == "member").returning(User.id))
            if removed is None:
                raise LdsError("not_found", "no such workspace member", status=404)
            await s.commit()

    def _throttle(self, key: str) -> None:
        _count, until = self._failures.get(key, (0, 0.0))
        if time.monotonic() < until:
            raise LdsError("too_many_attempts", "too many failed logins, wait and retry", status=429)

    def _fail(self, key: str) -> None:
        count, _ = self._failures.get(key, (0, 0.0))
        count += 1
        delay = min(2 ** max(0, count - 3), 300) if count >= 3 else 0
        self._failures[key] = (count, time.monotonic() + delay)

    async def login(self, username: str, password: str, client: str) -> tuple[str, AuthSession]:
        self._throttle(client)
        async with self.db.session() as s:
            user = await s.scalar(select(User).where(User.username == username))
        # Hash even for unknown users so timing does not reveal which usernames exist.
        ok = verify_password(password, user.password_hash if user else hash_password("x" * 12))
        if not user or not ok:
            self._fail(client)
            raise LdsError("bad_credentials", "wrong username or password", status=401)
        self._failures.pop(client, None)
        raw = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        sess = AuthSession(
            id=sha256_hex(raw),
            user_id=user.id,
            csrf_token=secrets.token_urlsafe(32),
            expires_at=now + self.ttl,
            last_seen_at=now,
        )
        async with self.db.session() as s:
            await s.execute(delete(AuthSession).where(AuthSession.expires_at < now))
            s.add(sess)
            await s.commit()
        return raw, sess

    async def logout(self, raw: str) -> None:
        async with self.db.session() as s:
            await s.execute(delete(AuthSession).where(AuthSession.id == sha256_hex(raw)))
            await s.commit()

    async def change_password(self, user_id: str, old: str, new: str) -> None:
        self._check_password_policy(new)
        async with self.db.session() as s:
            user = await s.get(User, user_id)
            if user is None or not verify_password(old, user.password_hash):
                raise LdsError("bad_credentials", "current password is wrong", status=403)
            user.password_hash = hash_password(new)
            await s.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
            await s.commit()

    async def principal_from_session(self, raw: str) -> Principal | None:
        now = datetime.now(UTC)
        async with self.db.session() as s:
            sess = await s.get(AuthSession, sha256_hex(raw))
            if sess is None or sess.expires_at < now:
                return None
            user = await s.get(User, sess.user_id)
            if user is None:
                return None
            if (now - sess.last_seen_at).total_seconds() > 60:
                sess.last_seen_at = now
                sess.expires_at = now + self.ttl  # sliding expiration
                await s.commit()
            return Principal(user.id, user.username, "session", sess.csrf_token, role=user.role)

    async def principal_from_token(self, raw: str) -> Principal | None:
        async with self.db.session() as s:
            tok = await s.scalar(select(ApiToken).where(ApiToken.token_hash == sha256_hex(raw)))
            if tok is None:
                return None
            now = datetime.now(UTC)
            if tok.last_used_at is None or (now - tok.last_used_at).total_seconds() > 60:
                tok.last_used_at = now
                await s.commit()
            return Principal(None, f"token:{tok.name}", "token", scope=tok.scope)

    async def create_token(self, name: str, scope: str = "full") -> tuple[str, ApiToken]:
        if scope not in TOKEN_SCOPES:
            raise LdsError("bad_scope", f"a token's scope is {' or '.join(TOKEN_SCOPES)}", status=422)
        raw = "lds_" + secrets.token_urlsafe(32)
        tok = ApiToken(name=name[:128], token_hash=sha256_hex(raw), prefix=raw[:10], scope=scope)
        async with self.db.session() as s:
            s.add(tok)
            await s.commit()
        return raw, tok

    async def list_tokens(self) -> list[ApiToken]:
        async with self.db.session() as s:
            return list((await s.scalars(select(ApiToken).order_by(ApiToken.created_at))).all())

    async def delete_token(self, token_id: str) -> None:
        async with self.db.session() as s:
            await s.execute(delete(ApiToken).where(ApiToken.id == token_id))
            await s.commit()

    async def ensure_cli_token(self) -> None:
        """Keep a token for the local `lds` CLI in <data>/cli-token (0600)."""
        if self.cli_token_path.exists():
            raw = self.cli_token_path.read_text(encoding="utf-8").strip()
            if await self.principal_from_token(raw) is not None:
                return
        raw, _ = await self.create_token("cli (local file)")
        _write_private(self.cli_token_path, raw)
