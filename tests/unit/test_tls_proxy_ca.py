"""Local CA for the TLS proxy: a real CA cert, per-host leaf certs it signs, caching, IP SANs, persistence."""

import ipaddress

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from lds.core.paths import others_may_open
from lds.runtime.tls_proxy.ca import LocalCA


def test_ca_is_a_ca_persisted_with_a_private_key(tmp_path):
    ca = LocalCA(tmp_path)
    assert ca.ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
    assert ca.ca_cert_path.exists() and (tmp_path / "lds-tls-ca.key").exists()
    assert others_may_open(tmp_path / "lds-tls-ca.key") is None  # key not group/world readable
    assert (tmp_path / "lds-tls-ca.key").stat().st_mode & 0o777 == 0o600
    assert LocalCA(tmp_path).ca_cert.serial_number == ca.ca_cert.serial_number  # reload keeps the same CA


def test_the_ca_key_is_created_private_not_narrowed_after_writing(tmp_path, monkeypatch):
    """The key file has mode 0600 from its creation: no moment where the umask's mode lets another user read it."""
    import os
    from pathlib import Path

    monkeypatch.setattr(Path, "chmod", lambda *_a, **_k: None)  # a later chmod would hide a broader creation mode
    old = os.umask(0o022)
    try:
        LocalCA(tmp_path)
    finally:
        os.umask(old)
    assert (tmp_path / "lds-tls-ca.key").stat().st_mode & 0o777 == 0o600


def test_leaf_is_signed_by_the_ca_for_the_host(tmp_path):
    ca = LocalCA(tmp_path)
    cert_pem, _ = ca.leaf_for("example.com")
    cert = x509.load_pem_x509_certificate(cert_pem)
    assert cert.issuer == ca.ca_cert.subject
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["example.com"]
    assert ExtendedKeyUsageOID.SERVER_AUTH in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    # the CA's public key verifies the leaf signature
    ca.ca_cert.public_key().verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))


def test_leaf_is_cached_and_ip_hosts_get_an_ip_san(tmp_path):
    ca = LocalCA(tmp_path)
    assert ca.leaf_for("example.com") is ca.leaf_for("example.com")  # memoized
    cert = x509.load_pem_x509_certificate(ca.leaf_for("1.2.3.4")[0])
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("1.2.3.4")]
