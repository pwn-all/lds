"""The control protocol keeps a runtime's 4xx: 409 automation_disabled, obscured or handoff_pending reach REST and MCP
as 409; any other runtime error stays 502 (lds.runtime.control)."""

import pytest

from lds.core.errors import LdsError
from lds.runtime import control


@pytest.mark.parametrize(
    ("raised", "status"),
    [
        (LdsError("automation_disabled", "off", status=409, hint="turn on Automation"), 409),
        (LdsError("bad_url", "only http(s)"), 400),  # LdsError's default
        (LdsError("not_found", "no tab", status=404), 404),
        (LdsError("busy", "later", status=503), 502),  # the runtime's own failure is a bad gateway for the server
        (RuntimeError("boom"), 502),
    ],
)
async def test_call_keeps_a_runtime_4xx(tmp_path, raised, status):
    server = control.ControlServer(tmp_path / "c.sock")

    async def fail(_p):
        raise raised

    server.methods["fail"] = fail
    await server.start()
    try:
        with pytest.raises(LdsError) as e:
            await control.call(server.path, "fail")
    finally:
        await server.stop()
    assert e.value.status == status
    if isinstance(raised, LdsError):
        assert (e.value.code, e.value.message, e.value.hint) == (raised.code, raised.message, raised.hint)
