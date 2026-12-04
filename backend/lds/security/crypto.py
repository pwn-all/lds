"""Password hashing and passphrase encryption (scrypt + AES-256-GCM)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from lds.core.errors import LdsError

_N, _R, _P = 2**15, 8, 1
_MAXMEM = 64 * 1024 * 1024


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode(), validate=True)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, n, r, p, salt, dk = encoded.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(
            password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), maxmem=_MAXMEM, dklen=32
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, _unb64(dk))


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _check_passphrase(passphrase: str) -> None:
    if len(passphrase) < 8:
        raise LdsError("weak_passphrase", "the passphrase must have at least 8 characters")


def _new_kdf() -> dict[str, Any]:
    return {"name": "scrypt", "n": _N, "r": _R, "p": _P, "salt": _b64(os.urandom(16))}


def _derive(passphrase: str, kdf: dict[str, Any]) -> bytes:
    if kdf.get("name") != "scrypt":
        raise LdsError("bad_secret_bundle", "unsupported KDF")
    n, r, p = int(kdf["n"]), int(kdf["r"]), int(kdf["p"])
    if n > 2**20 or r > 16 or p > 4:  # refuse KDF parameters chosen to exhaust memory/CPU
        raise LdsError("bad_secret_bundle", "KDF parameters out of range")
    return hashlib.scrypt(
        passphrase.encode(), salt=_unb64(kdf["salt"]), n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32
    )


def encrypt_with_passphrase(plaintext: bytes, passphrase: str) -> dict[str, Any]:
    _check_passphrase(passphrase)
    kdf, nonce = _new_kdf(), os.urandom(12)
    ct = AESGCM(_derive(passphrase, kdf)).encrypt(nonce, plaintext, b"lds-export-v1")
    return {
        "format": "lds-export-v1",
        "kdf": kdf,
        "cipher": "AES-256-GCM",
        "nonce": _b64(nonce),
        "ciphertext": _b64(ct),
    }


def decrypt_with_passphrase(doc: dict[str, Any], passphrase: str) -> bytes:
    try:
        if doc.get("format") != "lds-export-v1":
            raise LdsError("bad_secret_bundle", "unsupported secret bundle format")
        key = _derive(passphrase, doc["kdf"])
        return AESGCM(key).decrypt(_unb64(doc["nonce"]), _unb64(doc["ciphertext"]), b"lds-export-v1")
    except InvalidTag as e:
        raise LdsError("bad_passphrase", "wrong passphrase or corrupted secret bundle") from e
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        raise LdsError("bad_secret_bundle", f"malformed secret bundle: {e}") from e


# Large files (browser data in packages and snapshots), same scrypt + AES-256-GCM, streamed:
# magic | header length (4 bytes, big endian) | header JSON (KDF, nonce; authenticated) | ciphertext | 16-byte tag.
FILE_MAGIC = b"LDSENC1\n"
_CHUNK = 1 << 20


def encrypt_file(src: Path, dst: Path, passphrase: str) -> None:
    _check_passphrase(passphrase)
    kdf, nonce = _new_kdf(), os.urandom(12)
    header = json.dumps({"format": "lds-file-v1", "kdf": kdf, "cipher": "AES-256-GCM", "nonce": _b64(nonce)}).encode()
    enc = Cipher(algorithms.AES(_derive(passphrase, kdf)), modes.GCM(nonce)).encryptor()
    enc.authenticate_additional_data(header)
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with src.open("rb") as fi, os.fdopen(fd, "wb") as fo:
        fo.write(FILE_MAGIC + len(header).to_bytes(4, "big") + header)
        while chunk := fi.read(_CHUNK):
            fo.write(enc.update(chunk))
        fo.write(enc.finalize() + enc.tag)


def decrypt_file(src: Path, dst: Path, passphrase: str) -> None:
    """Inverse of encrypt_file. dst is kept only if the whole file authenticates (wrong passphrase, damage)."""
    size = src.stat().st_size
    with src.open("rb") as fi:
        head = fi.read(12)
        n = int.from_bytes(head[8:12], "big")
        if head[:8] != FILE_MAGIC or n > 4096 or 12 + n + 16 > size:
            raise LdsError("bad_encrypted_file", f"{src.name} is not an LDS encrypted file")
        header = fi.read(n)
        try:
            doc = json.loads(header)
            nonce = _unb64(doc["nonce"])
            if doc.get("format") != "lds-file-v1" or len(nonce) != 12:
                raise ValueError("unsupported format")
            key = _derive(passphrase, doc["kdf"])
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            raise LdsError("bad_encrypted_file", f"malformed encrypted file header: {e}") from e
        fi.seek(size - 16)
        tag = fi.read(16)
        fi.seek(12 + n)
        dec = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        dec.authenticate_additional_data(header)
        left = size - 16 - 12 - n
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as fo:
                while left:
                    chunk = fi.read(min(_CHUNK, left))
                    if not chunk:
                        raise LdsError("bad_encrypted_file", f"{src.name} is truncated")
                    left -= len(chunk)
                    fo.write(dec.update(chunk))
                fo.write(dec.finalize())
        except InvalidTag as e:
            dst.unlink(missing_ok=True)
            raise LdsError("bad_passphrase", "wrong passphrase or corrupted encrypted file") from e
        except BaseException:
            dst.unlink(missing_ok=True)
            raise


def dumps_bundle(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc, indent=2).encode()


# A profile's data at rest (profile password): an X25519 key pair per profile. Sealing needs only the public key, so
# whoever sees the browser stop (the server, also after a restart, or the next start) encrypts the data again without
# the password; opening needs the private key, wrapped with the password (scrypt + AES-256-GCM, as an export).
# Stream: magic | header length (4 bytes) | header JSON (ephemeral public key, nonce; authenticated) | data | tag.
SEAL_MAGIC = b"LDSSEAL1"


def new_data_key(password: str) -> dict[str, Any]:
    key = X25519PrivateKey.generate()
    return {"public": _b64(key.public_key().public_bytes_raw()), "private": wrap_data_key(key, password)}


def wrap_data_key(key: X25519PrivateKey, password: str) -> dict[str, Any]:
    return encrypt_with_passphrase(key.private_bytes_raw(), password)


def open_data_key(doc: dict[str, Any], password: str) -> X25519PrivateKey:
    try:
        return X25519PrivateKey.from_private_bytes(decrypt_with_passphrase(doc["private"], password))
    except LdsError as e:
        if e.code == "bad_passphrase":
            raise LdsError("bad_password", "wrong password for this profile's data", status=403) from e
        raise


def _seal_key(shared: bytes, epk: bytes, public: bytes) -> bytes:
    return HKDF(SHA256(), 32, salt=None, info=b"lds-sealed-v1" + epk + public).derive(shared)


class SealWriter:
    """File-like writer (for tarfile mode "w|") that encrypts to `public` into `f`; call finish() at the end."""

    def __init__(self, f: Any, public: str) -> None:
        recipient = _unb64(public)
        eph, nonce = X25519PrivateKey.generate(), os.urandom(12)
        epk = eph.public_key().public_bytes_raw()
        header = json.dumps({"format": "lds-sealed-v1", "epk": _b64(epk), "nonce": _b64(nonce)}).encode()
        key = _seal_key(eph.exchange(X25519PublicKey.from_public_bytes(recipient)), epk, recipient)
        self.f, self.enc = f, Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        self.enc.authenticate_additional_data(header)
        f.write(SEAL_MAGIC + len(header).to_bytes(4, "big") + header)

    def write(self, data: bytes) -> int:
        self.f.write(self.enc.update(data))
        return len(data)

    def finish(self) -> None:
        self.f.write(self.enc.finalize() + self.enc.tag)


class SealReader:
    """File-like reader (for tarfile mode "r|") of a SealWriter stream. The data is authenticated only by finish(),
    after the last byte: nothing read before it returns may be used."""

    def __init__(self, f: Any, key: X25519PrivateKey) -> None:
        size = os.fstat(f.fileno()).st_size
        head = f.read(12)
        n = int.from_bytes(head[8:12], "big")
        if head[:8] != SEAL_MAGIC or n > 4096 or 12 + n + 16 > size:
            raise LdsError("bad_sealed_data", "the profile's encrypted data is not an LDS sealed file")
        header = f.read(n)
        try:
            doc = json.loads(header)
            epk, nonce = _unb64(doc["epk"]), _unb64(doc["nonce"])
            if doc.get("format") != "lds-sealed-v1" or len(nonce) != 12:
                raise ValueError("unsupported format")
            public = key.public_key().public_bytes_raw()
            sym = _seal_key(key.exchange(X25519PublicKey.from_public_bytes(epk)), epk, public)
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            raise LdsError("bad_sealed_data", f"malformed sealed data header: {e}") from e
        f.seek(size - 16)
        tag = f.read(16)
        f.seek(12 + n)
        self.f, self.left = f, size - 16 - 12 - n
        self.dec = Cipher(algorithms.AES(sym), modes.GCM(nonce, tag)).decryptor()
        self.dec.authenticate_additional_data(header)

    def read(self, size: int = -1) -> bytes:
        chunk = self.f.read(self.left if size < 0 else min(size, self.left))
        self.left -= len(chunk)
        return self.dec.update(chunk)

    def finish(self) -> None:
        while self.read(_CHUNK):  # tar padding the extraction did not read
            pass
        if self.left:
            raise LdsError("bad_sealed_data", "the profile's encrypted data is truncated")
        try:
            self.dec.finalize()
        except InvalidTag as e:
            raise LdsError("bad_sealed_data", "the profile's encrypted data is damaged (authentication failed)") from e
