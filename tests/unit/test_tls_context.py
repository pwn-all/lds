"""Round 12 (Windows Server 2025): a network's DoH check failed with "unable to get local issuer certificate" for
Cloudflare's resolver; Python there sees only the roots the Windows store already holds. LDS's own TLS clients
(DoH, the variations seed) take certifi's bundle on top of the system's."""

import ssl


def test_lds_tls_clients_trust_the_system_store_and_certifis_bundle():
    import certifi

    from lds.core.tls import client_context

    ctx = client_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    bundle = ssl.create_default_context(cafile=certifi.where())
    assert ctx.cert_store_stats()["x509_ca"] >= bundle.cert_store_stats()["x509_ca"] > 100
