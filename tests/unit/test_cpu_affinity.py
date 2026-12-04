"""resource_limits.cpu_cores holds the browser's process tree to that many logical CPUs (Linux:
sched_setaffinity before exec; Windows: the host's job object), so the cores hardwareConcurrency reports are the ones
Web Workers get; without it a hardwareConcurrency below the host's count does, never fewer than 3
CPUs; validation says where it is not so."""

from __future__ import annotations

import subprocess
import sys

import pytest

from lds.platform import cpu_affinity
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.services.consistency import Context, validate


def ctx(**kw):
    kw.setdefault("build_patch", {"features": ["swiftshader_affinity"]})
    return Context(runtime="chromium", isolation="process", build_version="158.0.8127.88", host="linux", **kw)


def codes(env, **kw):
    return {i["code"]: i["level"] for i in validate(env, ctx(**kw)).issues}


def test_a_profile_gets_its_count_of_this_hosts_cpus_spread_by_its_id(monkeypatch):
    monkeypatch.setattr(cpu_affinity, "host_cpus", lambda: list(range(8)))
    a, b = cpu_affinity.choose(2, "profile-a"), cpu_affinity.choose(2, "profile-b")
    assert len(a) == len(b) == 2 and set(a) <= set(range(8)) and a == cpu_affinity.choose(2, "profile-a")
    assert len(cpu_affinity.choose(2.5, "p")) == 3  # a fraction is a whole CPU
    assert cpu_affinity.choose(8, "p") == cpu_affinity.choose(None, "p") == []  # all of them: nothing to restrict
    assert cpu_affinity.mask([0, 3]) == 0b1001


def test_the_count_held_is_cpu_cores_else_hardware_concurrency_below_the_hosts_and_at_least_three():
    assert cpu_affinity.cores(None, 4, 32) == 4  # the default: hardwareConcurrency's
    assert cpu_affinity.cores(None, 32, 32) is None and cpu_affinity.cores(None, 64, 32) is None  # not below: all
    assert cpu_affinity.cores(None, None, 32) is None  # no count of the profile's: all
    assert cpu_affinity.cores(6, 4, 32) == 6 and cpu_affinity.cores(2.5, None, 32) == 3  # cpu_cores, a whole CPU
    assert cpu_affinity.cores(None, 2, 32) == cpu_affinity.cores(1, None, 32) == 3  # 1-2 hung Chromium on Windows


def test_validation_says_whether_the_workers_get_the_reported_cores(monkeypatch):
    monkeypatch.setattr(cpu_affinity, "supported", lambda: True)
    four = Env(hardware_concurrency=4)
    assert codes(four, host_cpus=32)["cpu_affinity_default"] == "info"  # held to hardwareConcurrency by default
    assert not {"cpu_affinity_default", "cpu_cores_hardware_concurrency"} & set(
        codes(four, host_cpus=32, cpu_cores=4))  # fmt: skip
    assert codes(four, host_cpus=32, cpu_cores=6)["cpu_cores_hardware_concurrency"] == "warning"
    assert codes(four, host_cpus=32, cpu_cores=2)["cpu_cores_minimum"] == "info"  # raised to 3, sees 3 not 4
    assert codes(Env(hardware_concurrency=2), host_cpus=32)["cpu_cores_minimum"] == "info"
    assert codes(Env(hardware_concurrency=64), host_cpus=8, cpu_cores=64)["cpu_cores_all"] == "info"
    assert not {"cpu_affinity_default", "cpu_cores_all"} & set(codes(Env(hardware_concurrency=8), host_cpus=8))
    old = codes(four, host_cpus=32, cpu_cores=6, build_patch={"features": []})  # before patch 0093: not applied
    assert old["cpu_affinity_build"] == "info" and "cpu_cores_hardware_concurrency" not in old
    monkeypatch.setattr(cpu_affinity, "supported", lambda: False)  # macOS
    mac = codes(four, host_cpus=10)
    assert mac["cpu_affinity_unsupported"] == "info" and "cpu_affinity_default" not in mac  # all CPUs


async def test_the_launch_pins_only_a_build_whose_swiftshader_keeps_to_the_cpus(api, container, tmp_path, monkeypatch):
    """with patch 0093 (swiftshader_affinity) the spec holds cpu_cores CPUs and, with no count of the
    profile's own, the page and SwiftShader are told that many (Windows counts the host's CPUs whatever the job's);
    an older build is not pinned (its SwiftShader never starts in a Windows job: the page hung)."""
    from lds.runtime.browser.emulation import NATIVE_FEATURES
    from tests.network.test_network_protections import fake_build

    monkeypatch.setattr(cpu_affinity, "supported", lambda: True)
    monkeypatch.setattr(cpu_affinity, "host_cpus", lambda: list(range(32)))
    new = await fake_build(container, tmp_path, NATIVE_FEATURES | {"swiftshader_affinity"})
    old = await fake_build(container, tmp_path)

    async def spec(build, env=None, cores=2):
        body = {"name": "c", "browser_build_id": build, "resource_limits": {"cpu_cores": cores}, "environment": env}
        p = (await api.post("/profiles", json={k: v for k, v in body.items() if v is not None})).json()
        return (await container.browsers._build_spec(await container.profiles.get(p["id"])))[0]

    s = await spec(new, {"webgl": "swiftshader"})  # cpu_cores 2: at least 3
    assert len(s.cpu_affinity) == 3 and s.environment["hardware_concurrency"] == 3
    assert {"--lds-hardware-concurrency=3", "--lds-swiftshader-threads=3"} <= set(s.args)
    assert (await spec(new, {"hardware_concurrency": 4})).environment["hardware_concurrency"] == 4  # the profile's
    s = await spec(new, {"hardware_concurrency": 6}, cores=None)  # no cpu_cores: held to hardwareConcurrency's 6
    assert len(s.cpu_affinity) == 6 and s.environment["hardware_concurrency"] == 6
    assert (await spec(new, {"hardware_concurrency": 32}, cores=None)).cpu_affinity == []  # not below: every CPU
    assert (await spec(new, cores=None)).cpu_affinity == []  # no count of its own: every CPU
    s = await spec(old)
    assert s.cpu_affinity == [] and s.environment["hardware_concurrency"] is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="sched_setaffinity is Linux's")
def test_the_child_and_what_it_starts_run_on_the_chosen_cpus():
    cpus = cpu_affinity.host_cpus()[:1]
    probe = "import os, subprocess, sys; print(sorted(os.sched_getaffinity(0)), subprocess.run([sys.executable, " \
            "'-c', 'import os; print(sorted(os.sched_getaffinity(0)))'], capture_output=True, text=True).stdout)"
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True,
                         preexec_fn=lambda: cpu_affinity.pin_this_process(cpus)).stdout.split()
    assert out == [str(cpus).replace(" ", ""), str(cpus).replace(" ", "")]
