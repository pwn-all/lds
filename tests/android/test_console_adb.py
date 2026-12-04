"""Emulator console protocol and adb argument building (no emulator needed)."""

import asyncio

import pytest

from lds.core.errors import LdsError
from lds.runtime.android import console as con
from lds.runtime.android.adb import check_package, input_text_args
from lds.runtime.android.manager import AndroidRuntimeManager
from lds.schemas.template import AndroidDeviceSpec


class FakeConsole:
    """Speaks the emulator console protocol: banner, auth, OK/KO replies."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.received: list[str] = []

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.write(b"Android Console: Authentication required\r\nAndroid Console: type 'auth <auth_token>'\r\nOK\r\n")
        authed = False
        while line := (await r.readline()).decode().strip():
            if line.startswith("auth "):
                authed = line.split(" ", 1)[1] == self.token
                w.write(b"Android Console: type 'help' for a list of commands\r\nOK\r\n" if authed
                        else b"KO: authentication token does not match\r\n")
            elif not authed:
                w.write(b"KO: unknown command, try 'help'\r\n")
            else:
                self.received.append(line)
                if line == "avd snapshot list":
                    w.write(b"List of snapshots present on all disks:\r\n ID   TAG   VM SIZE\r\n"
                            b" --   clean   250M\r\nOK\r\n")
                elif line.startswith("bogus"):
                    w.write(b"KO: unknown command\r\n")
                elif line == "kill":  # the emulator answers and hangs up without a bare OK
                    w.write(b"OK: killing emulator, bye bye\r\n")
                    await w.drain()
                    break
                else:
                    w.write(b"OK\r\n")
            await w.drain()
        w.close()


async def test_console_auth_commands_and_errors(tmp_path):
    fake = FakeConsole("s3cret")
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    token = tmp_path / ".emulator_console_auth_token"
    token.write_text("s3cret\n")
    c = con.EmulatorConsole(port, token)
    for cmd in [con.geo_fix(37.6173, 55.7558, 120), con.sensor_set("acceleration", [0, 9.81, 0]),
                *con.power(42, ac=False, status="discharging"), *con.network("lte", "umts"),
                con.sms("+15551234567", "hello\nC:\\dir"), con.call("call", "5551234")]:
        await c.command(cmd)
    assert fake.received == ["geo fix 37.6173000 55.7558000 120.0", "sensor set acceleration 0:9.81:0",
                             "power capacity 42", "power ac off", "power status discharging", "network speed lte",
                             "network delay umts", "sms send +15551234567 hello\\nC:\\\\dir", "gsm call 5551234"]
    assert con.snapshot_names(await c.command(con.snapshot("list"))) == ["clean"]  # not the header's words
    assert await c.command("kill") == ""  # an "OK: ..." reply ends the command
    with pytest.raises(LdsError) as e:
        await c.command("bogus")
    assert e.value.code == "console_error"
    token.write_text("wrong")
    with pytest.raises(LdsError):
        await c.command("power capacity 50")
    server.close()


@pytest.mark.parametrize("bad", [lambda: con.geo_fix(200, 0), lambda: con.sensor_set("x-ray", [1]),
                                 lambda: con.power(101), lambda: con.network("warp9"), lambda: con.sms("12", "x"),
                                 lambda: con.call("dial", "5551234"), lambda: con.snapshot("save", "../x"),
                                 lambda: check_package("com.evil; rm -rf /"), lambda: check_package("com.ok\n"),
                                 lambda: input_text_args("a\nb"), lambda: input_text_args("привет")])
def test_validation(bad):
    with pytest.raises(LdsError):
        bad()


def test_input_text_is_quoted_for_the_device_shell():
    # `input text` turns only "%s" into a space; a lone % is typed as is (checked on the device by the boot test)
    assert input_text_args("it's 100% ok") == ["'it'\"'\"'s%s100%%sok'"]
    assert input_text_args("%s %s") == ["%", "s%s%", "s"]


def test_avd_config_overrides(tmp_path):
    cfg = tmp_path / "config.ini"
    cfg.write_text("hw.ramSize=1536\nimage.sysdir.1=system-images/android-34/google_apis/x86_64/\n")
    spec = AndroidDeviceSpec(ram_mb=3072, cores=2, screen={"width": 1080, "height": 2400, "density": 420})
    AndroidRuntimeManager.write_config(cfg, spec, webcam=True)
    text = cfg.read_text()
    assert "hw.ramSize=3072" in text and "hw.cpu.ncore=2" in text and "hw.lcd.density=420" in text
    assert "hw.camera.back=webcam0" in text and "image.sysdir.1=system-images/android-34" in text
