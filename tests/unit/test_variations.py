"""Google's variations for Chrome identities (lds.services.variations, patch 0073): the seed
cache, the server's answer, and the launch switches of a profile's platform and client state."""

import base64
import gzip
import json
import os
import time

import pytest

from lds.core.errors import LdsError
from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services import variations

GZ = gzip.compress(b"seed")


def env(**ch):
    return BrowserEnvironmentConfig.model_validate({"client_hints": {"brand": "Google Chrome", **ch}})


def client(flags):
    v = next(f for f in flags if f.startswith("--lds-variations-client="))
    return json.loads(base64.b64decode(v.partition("=")[2]))


def test_a_chrome_identity_gets_its_platforms_studies_and_its_client_state(tmp_path):
    seed = tmp_path / "s.json"
    win = env(platform="Windows", platform_version="19.0.0", architecture="x86", bitness="64")
    flags = emulation.variations_flags(win, {"variations_client"}, seed, "US")
    assert flags[:3] == [f"--variations-test-seed-path={seed}", "--fake-variations-channel=stable",
                         "--fake-variations-platform=win"]  # fmt: skip
    assert "--variations-override-country=us" in flags
    assert client(flags) == {"form_factor": "desktop", "cpu": "x86_64", "os_version": "10.0.26100"}
    phone = BrowserEnvironmentConfig.model_validate({"mobile": True, "client_hints": {
        "brand": "Google Chrome", "platform": "Android", "platform_version": "15.0.0", "model": "Pixel 9a",
        "mobile": True}})  # fmt: skip
    got = emulation.variations_flags(phone, {"variations_client"}, seed, None)
    assert "--fake-variations-platform=android" in got and not any("override-country" in f for f in got)
    assert client(got) == {"form_factor": "phone", "cpu": "arm64", "os_version": "15.0.0", "hardware_class": "Pixel 9a"}
    mac = env(platform="macOS", platform_version="15.5.0", architecture="arm")
    assert client(emulation.variations_flags(mac, {"variations_client"}, seed, "de"))["cpu"] == "arm64"
    assert not any("lds-variations-client" in f for f in emulation.variations_flags(win, set(), seed, "US"))


def test_other_browsers_and_a_profile_without_a_seed_get_none(tmp_path):
    edge = BrowserEnvironmentConfig.model_validate({"client_hints": {"brand": "Microsoft Edge", "platform": "Windows"}})
    assert emulation.variations_flags(edge, {"variations_client"}, tmp_path / "s", "us") == []
    assert emulation.variations_flags(env(platform="Windows"), {"variations_client"}, None, "us") == []
    assert emulation.variations_flags(BrowserEnvironmentConfig(), {"variations_client"}, tmp_path / "s", "us") == []
    assert [emulation.windows_os_version(v) for v in ("19.0.0", "15.0.0", "13.0.0", "10.0.0", "0.3.0")] == [
        "10.0.26100", "10.0.22621", "10.0.22000", "10.0.19045", "6.3.9600"]  # fmt: skip


async def test_the_seed_is_fetched_through_the_network_and_kept_for_half_an_hour(tmp_path, monkeypatch):
    asked = []

    async def fetch(spec, osname, major):
        asked.append((spec, osname, major))
        return GZ, "c2ln"

    class Nets:
        async def resolved_spec(self, nid):
            return {"kind": "socks5", "id": nid}

    monkeypatch.setattr(variations, "fetch_seed", fetch)
    path = await variations.seed_file(Nets(), tmp_path, "n1", "win", 158)
    assert json.loads(path.read_text()) == {"variations_compressed_seed": base64.b64encode(GZ).decode(),
                                            "variations_seed_signature": "c2ln"}  # fmt: skip
    assert asked == [({"kind": "socks5", "id": "n1"}, "win", 158)]
    assert await variations.seed_file(Nets(), tmp_path, None, "win", 158) == path and len(asked) == 1  # fresh
    old = time.time() - variations.FRESH_S - 1
    os.utime(path, (old, old))

    async def down(*_a):
        raise LdsError("seed_failed", "no answer")

    monkeypatch.setattr(variations, "fetch_seed", down)
    assert await variations.seed_file(Nets(), tmp_path, None, "win", 158) == path  # a failed fetch keeps the copy
    assert await variations.seed_file(Nets(), tmp_path, None, "mac", 158) is None  # none yet: no field trials


def test_the_servers_answer_is_a_signed_gzip_seed():
    ok = b"HTTP/1.1 200 OK\r\nIM: gzip\r\nX-Seed-Signature: c2ln\r\nContent-Length: %d\r\n\r\n" % len(GZ) + GZ
    assert variations.parse_answer(ok + b"trailing") == (GZ, "c2ln")
    chunked = (b"HTTP/1.1 200 OK\r\nim: gzip\r\nx-seed-signature: c2ln\r\nTransfer-Encoding: chunked\r\n\r\n"
               + b"%x\r\n" % len(GZ) + GZ + b"\r\n0\r\n\r\n")  # fmt: skip
    assert variations.parse_answer(chunked) == (GZ, "c2ln")
    for bad in (ok.replace(b"200 OK", b"304 Not Modified"), ok.replace(b"IM: gzip\r\n", b""),
                ok.replace(b"X-Seed-Signature: c2ln\r\n", b""), ok.replace(GZ, b"x" * len(GZ))):  # fmt: skip
        with pytest.raises(LdsError):
            variations.parse_answer(bad)
