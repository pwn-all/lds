"""Android Emulator console client (telnet-style protocol on 127.0.0.1:<console port>)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from lds.core.errors import LdsError

# Commands LDS sends; arguments are validated before formatting (nothing user-supplied reaches the
# console unescaped).
_NUM = r"-?\d+(\.\d+)?"


class EmulatorConsole:
    def __init__(self, port: int, token_path: Path | None = None, host: str = "127.0.0.1") -> None:
        self.port = port
        self.host = host
        self.token_path = token_path or Path.home() / ".emulator_console_auth_token"

    async def _read_reply(self, reader: asyncio.StreamReader, timeout: float) -> str:
        lines: list[str] = []
        while True:
            raw = await asyncio.wait_for(reader.readline(), timeout)
            if not raw:
                raise LdsError("console_closed", "emulator console closed the connection")
            line = raw.decode(errors="replace").rstrip("\r\n")
            if line == "OK" or line.startswith("OK:"):  # "OK: killing emulator, bye bye", then it hangs up
                return "\n".join(lines)
            if line.startswith("KO"):
                raise LdsError("console_error", line[3:].strip() or "command failed")
            lines.append(line)

    async def command(self, cmd: str, timeout: float = 15) -> str:
        if "\n" in cmd or "\r" in cmd:
            raise LdsError("bad_command", "console commands are single lines")
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
        except (OSError, TimeoutError) as e:
            raise LdsError("console_unreachable", f"emulator console on port {self.port}: {e}", status=503) from e
        try:
            await self._read_reply(reader, timeout)  # banner up to the first OK
            if self.token_path.exists():
                writer.write(f"auth {self.token_path.read_text(encoding='utf-8').strip()}\n".encode())
                await writer.drain()
                await self._read_reply(reader, timeout)
            writer.write(cmd.encode() + b"\n")
            await writer.drain()
            return await self._read_reply(reader, timeout)
        except TimeoutError as e:
            raise LdsError("console_timeout", f"no reply to {cmd.split()[0]}") from e
        finally:
            writer.close()


def geo_fix(longitude: float, latitude: float, altitude: float | None = None) -> str:
    if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
        raise LdsError("bad_location", "longitude/latitude out of range")
    return f"geo fix {longitude:.7f} {latitude:.7f}" + (f" {altitude:.1f}" if altitude is not None else "")


SENSORS = {
    "acceleration",
    "gyroscope",
    "magnetic-field",
    "orientation",
    "temperature",
    "proximity",
    "light",
    "pressure",
    "humidity",
    "magnetic-field-uncalibrated",
    "gyroscope-uncalibrated",
}


def sensor_set(name: str, values: list[float]) -> str:
    if name not in SENSORS or not 1 <= len(values) <= 3:
        raise LdsError("bad_sensor", f"unknown sensor {name} or wrong number of values")
    return f"sensor set {name} " + ":".join(f"{v:g}" for v in values)


def power(capacity: int | None = None, ac: bool | None = None, status: str | None = None) -> list[str]:
    cmds = []
    if capacity is not None:
        if not 0 <= capacity <= 100:
            raise LdsError("bad_power", "capacity is 0..100")
        cmds.append(f"power capacity {capacity}")
    if ac is not None:
        cmds.append(f"power ac {'on' if ac else 'off'}")
    if status is not None:
        if status not in {"unknown", "charging", "discharging", "not-charging", "full"}:
            raise LdsError("bad_power", f"unknown power status {status}")
        cmds.append(f"power status {status}")
    return cmds


NET_SPEEDS = {"gsm", "hscsd", "gprs", "edge", "umts", "hsdpa", "lte", "evdo", "5g", "full"}
NET_DELAYS = {"gsm", "edge", "umts", "none"}


def network(speed: str | None = None, delay: str | None = None) -> list[str]:
    cmds = []
    if speed is not None:
        if speed not in NET_SPEEDS and not re.fullmatch(r"\d{1,7}(:\d{1,7})?", speed):
            raise LdsError("bad_network", "speed is a preset or <up>[:<down>] kbps")
        cmds.append(f"network speed {speed}")
    if delay is not None:
        if delay not in NET_DELAYS and not re.fullmatch(r"\d{1,5}(:\d{1,5})?", delay):
            raise LdsError("bad_network", "delay is a preset or <min>[:<max>] ms")
        cmds.append(f"network delay {delay}")
    return cmds


def phone_number(n: str) -> str:
    if not re.fullmatch(r"\+?\d{3,15}", n):
        raise LdsError("bad_number", "phone number: 3-15 digits, optional +")
    return n


def sms(number: str, text: str) -> str:
    """The console takes \\n and \\\\ escapes in the text and rejects any other backslash ("badly formatted")."""
    if not text or len(text) > 1000:
        raise LdsError("bad_sms", "SMS text: 1-1000 characters")
    escaped = text.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return f"sms send {phone_number(number)} {escaped}"


def call(action: str, number: str) -> str:
    if action not in {"call", "accept", "busy", "cancel", "hold"}:
        raise LdsError("bad_call", f"unknown call action {action}")
    return f"gsm {action} {phone_number(number)}"


def snapshot_names(listing: str) -> list[str]:
    """Tags from `avd snapshot list`: rows are " --  <tag>  <size> ...", under a header line."""
    return re.findall(r"^\s*--\s+(\S+)", listing, re.M)


def snapshot(action: str, name: str | None = None) -> str:
    if action not in {"list", "save", "load", "delete"}:
        raise LdsError("bad_snapshot", action)
    if action == "list":
        return "avd snapshot list"
    if not name or not re.fullmatch(r"[\w.\-]{1,64}", name):
        raise LdsError("bad_snapshot", "snapshot name: 1-64 letters, digits, . _ -")
    return f"avd snapshot {action} {name}"
