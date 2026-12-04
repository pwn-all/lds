"""TLS client contexts for LDS's own connections through a dialer (a network's DoH check, Google's variations seed)."""

import ssl


def client_context() -> ssl.SSLContext:
    """The system's trust store plus certifi's Mozilla bundle (httpx's dependency): Python on Windows reads only the
    roots the system store already holds, as Windows fetches the others on demand and Python never asks, so a DoH
    resolver's chain failed there with "unable to get local issuer certificate" (round 12, Windows Server 2025)."""
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):  # no bundle: the system's store alone, as before
        pass
    return ctx
