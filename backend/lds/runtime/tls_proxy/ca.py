"""Local certificate authority for the MITM TLS proxy.

The proxy terminates the browser's TLS to re-originate it with a chosen JA3/JA4 (see __init__.py), which means it must
present a certificate the browser trusts for each host. This issues a stable local CA (the browser is told to trust it
once) and per-host leaf certificates signed by it. Keys are EC P-256; the CA is persisted so it survives restarts.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import ipaddress
import os
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_DAY = datetime.timedelta(days=1)
_PEM = serialization.Encoding.PEM
_PKCS8 = serialization.PrivateFormat.PKCS8
_NOENC = serialization.NoEncryption()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(_PEM, _PKCS8, _NOENC)


class LocalCA:
    """A local CA and a cache of per-host leaf certs signed by it. Thread-safe; leaf issuance is memoized per host."""

    ca_cert: x509.Certificate
    ca_key: ec.EllipticCurvePrivateKey

    def __init__(self, directory: str | Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._ca_cert_path = self.dir / "lds-tls-ca.pem"
        self._ca_key_path = self.dir / "lds-tls-ca.key"
        self._leaves: dict[str, tuple[bytes, bytes]] = {}
        self._lock = threading.Lock()
        self._load_or_create()

    def _load_or_create(self) -> None:
        if self._ca_cert_path.exists() and self._ca_key_path.exists():
            self.ca_cert = x509.load_pem_x509_certificate(self._ca_cert_path.read_bytes())
            key = serialization.load_pem_private_key(self._ca_key_path.read_bytes(), password=None)
            assert isinstance(key, ec.EllipticCurvePrivateKey)  # we only ever write an EC CA key
            self.ca_key = key
            return
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LDS Device Lab TLS Proxy CA")])
        self.ca_cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - _DAY)
            .not_valid_after(_now() + 3650 * _DAY)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.ca_key.public_key()), critical=False)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    key_cert_sign=True,
                    crl_sign=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .sign(self.ca_key, hashes.SHA256())
        )
        fd = os.open(self._ca_key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(_key_pem(self.ca_key))
        self._ca_cert_path.write_bytes(self.ca_pem)

    @property
    def ca_pem(self) -> bytes:
        return self.ca_cert.public_bytes(_PEM)

    @property
    def ca_cert_path(self) -> Path:
        return self._ca_cert_path

    def leaf_for(self, host: str) -> tuple[bytes, bytes]:
        """(cert_pem, key_pem) for `host`, signed by the CA, memoized. `host` may be a DNS name or an IP literal.
        Kept in the CA directory too, so every process on that directory (LDS and a session's proxy in a network
        namespace, lds.devicelab.tls) presents the same certificate for a host: the first one to issue it wins."""
        with self._lock:
            cached = self._leaves.get(host)
            if cached is not None:
                return cached
            path = self.dir / "leaves" / f"{hashlib.sha256(host.encode()).hexdigest()[:32]}.pem"
            if not path.exists():
                path.parent.mkdir(mode=0o700, exist_ok=True)
                cert, key = self._issue(host)
                tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(cert + key)
                with contextlib.suppress(FileExistsError):  # another process issued it meanwhile: its leaf wins
                    os.link(tmp, path)
                tmp.unlink()
            data = path.read_bytes()
            split = data.index(b"-----BEGIN PRIVATE KEY-----")
            pair = (data[:split], data[split:])
            self._leaves[host] = pair
            return pair

    def _issue(self, host: str) -> tuple[bytes, bytes]:
        key = ec.generate_private_key(ec.SECP256R1())
        try:
            san: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            san = x509.DNSName(host)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])]))
            .issuer_name(self.ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - _DAY)
            .not_valid_after(_now() + 397 * _DAY)
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.ca_key.public_key()), critical=False)
            .sign(self.ca_key, hashes.SHA256())
        )
        return cert.public_bytes(_PEM), _key_pem(key)
