"""capture/ (the lds-capture app): its server's tests (STUN, p0f, HTTP routes, recorded Chrome and Safari handshakes)
and its installer's checks (domain, self-test) run in LDS's unit suite too. Its TypeScript tests: `npm test` in capture/."""

from pathlib import Path

from capture.tests.test_check import Domain, Selftest  # noqa: F401
from capture.tests.test_server import Autosave, Http, P0f, Parsers, Stun  # noqa: F401


def test_the_two_tls_echo_copies_are_the_same_file():
    """backend/lds/diagnostics/tls_echo.py (LDS) and capture/server/tls_echo.py (lds-capture, published alone)."""
    root = Path(__file__).resolve().parents[2]
    lds = (root / "backend/lds/diagnostics/tls_echo.py").read_bytes()
    assert lds == (root / "capture/server/tls_echo.py").read_bytes(), "edit both copies of tls_echo.py"
