"""Offline test (REQUIREMENTS §15): the control plane runs in a namespace that *has* a default route (so
software believes it is online) and every packet leaving it except loopback is counted by nftables.
The control plane must send nothing; a profile's browser may, and its traffic is reported separately.

Root only; the server runs as the unprivileged test user (default `lds`, override LDS_TEST_USER) with
that user's interpreter and the backend under test.
"""

import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import lds

if sys.platform == "win32":  # its POSIX-only modules (fcntl, grp, pwd) do not import there
    pytest.skip("lds-helper's network namespaces are Linux's", allow_module_level=True)

import pwd  # POSIX only: after the skip

USER = os.environ.get("LDS_TEST_USER", "lds")
NS = "lds-offline-t"
pytestmark = [pytest.mark.root, pytest.mark.skipif(os.geteuid() != 0, reason="needs root")]

CLIENT = textwrap.dedent('''
    import httpx, json, sys, time
    base = "http://127.0.0.1:8799/api/v1"
    for _ in range(100):
        try:
            if httpx.get(base + "/health").status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    token = open(sys.argv[1] + "/cli-token").read().strip()
    c = httpx.Client(base_url=base, headers={"Authorization": "Bearer " + token}, timeout=180)
    def counters():
        return int(open(sys.argv[2]).read() or 0)
    steps = {}
    setup_token = open(sys.argv[1] + "/setup-token").read().strip()
    a = httpx.Client(base_url=base, timeout=60)
    assert a.post("/auth/setup", json={"setup_token": setup_token, "username": "admin",
                                        "password": "offline-pass-123"}).status_code == 200
    assert a.get("/", follow_redirects=True).status_code in (200, 404)
    r = httpx.get("http://127.0.0.1:8799/")
    steps["web_ui"] = r.status_code
    p = c.post("/profiles", json={"name": "offline", "template_id": "desktop-windows"}).json()
    steps["validate"] = c.post(f"/profiles/{p['id']}/validate").json()["state"]
    n = c.post("/networks", json={"name": "s", "kind": "socks5", "proxy": {"host": "192.0.2.50", "port": 1080}})
    steps["network_create"] = n.status_code
    imp = c.post("/imports/profiles", files={"file": ("p.yaml", b"name: from-yaml\\ngroup: offline-imports\\n")}).json()
    steps["import"] = len(imp["created"])
    steps["templates"] = len(c.get("/device-templates").json())
    steps["capabilities"] = len(c.get("/capabilities").json()["capabilities"])
    steps["doctor"] = c.get("/diagnostics").json()["status"]
    steps["control_plane_packets"] = counters()
    r = c.post(f"/profiles/{p['id']}/start", params={"wait": True})
    steps["browser_start"] = r.json().get("status", r.text)
    time.sleep(5)
    c.post(f"/profiles/{p['id']}/stop")
    steps["packets_after_browser"] = counters()
    print("RESULT " + json.dumps(steps))
''')


def sh(*argv, check=True, **kw):
    return subprocess.run(argv, capture_output=True, text=True, check=check, **kw)


def test_control_plane_sends_nothing_offline(tmp_path):
    try:
        pw = pwd.getpwnam(USER)
    except KeyError:
        pytest.skip(f"user {USER} missing")
    venv = Path(pw.pw_dir) / "venv" / "bin"
    if not (venv / "python").exists():
        pytest.skip("test user has no LDS venv")
    sh("ip", "netns", "del", NS, check=False)
    sh("ip", "netns", "add", NS)
    work = Path(f"/tmp/{NS}")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(mode=0o755)
    os.chown(work, pw.pw_uid, pw.pw_gid)
    try:
        sh("ip", "-n", NS, "link", "set", "lo", "up")
        sh("ip", "-n", NS, "link", "add", "dmy0", "type", "dummy")
        sh("ip", "-n", NS, "addr", "add", "192.0.2.1/24", "dev", "dmy0")
        sh("ip", "-n", NS, "link", "set", "dmy0", "up")
        sh("ip", "-n", NS, "route", "add", "default", "via", "192.0.2.254")
        sh("ip", "-n", NS, "-6", "route", "add", "default", "dev", "dmy0", check=False)
        sh("ip", "netns", "exec", NS, "nft", "-f", "-", input=textwrap.dedent("""
            table inet audit {
              counter leaving { }
              chain out {
                type filter hook output priority 0; policy accept;
                oifname "lo" accept
                # the kernel's own IPv6 housekeeping on dmy0 (router solicitation to ff02::2), neither LDS nor Chromium
                icmpv6 type { nd-router-solicit, nd-neighbor-solicit, mld2-listener-report } drop
                counter name "leaving" drop
              }
            }
            """))
        data = work / "data"
        counter_file = work / "packets"
        counter_file.write_text("0")
        counter_file.chmod(0o666)
        (work / "client.py").write_text(CLIENT)
        # the test user cannot read a checkout under a private home; run a copy of the backend under test
        backend = Path(lds.__file__).resolve().parents[1]
        shutil.copytree(backend, work / "backend", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if (backend.parent / "config").is_dir():
            shutil.copytree(backend.parent / "config", work / "config")
        for dirpath, _dirnames, filenames in os.walk(work):
            os.chmod(dirpath, 0o755)
            for name in filenames:
                path = Path(dirpath) / name
                path.chmod(path.stat().st_mode | 0o444)
        env = {
            "HOME": pw.pw_dir,
            "PATH": "/usr/bin:/bin",
            "LDS_DATA_DIR": str(data),
            "LDS_PORT": "8799",
            "PYTHONPATH": str(work / "backend"),
        }
        drop = ["setpriv", f"--reuid={pw.pw_uid}", f"--regid={pw.pw_gid}", "--init-groups"]
        server = subprocess.Popen(["ip", "netns", "exec", NS, *drop, str(venv / "python"), "-m", "lds", "serve"],
                                  env=env, stdout=subprocess.DEVNULL, stderr=(work / "server.log").open("w"))

        def read_counter() -> int:
            out = sh("ip", "netns", "exec", NS, "nft", "-j", "list", "counter", "inet", "audit", "leaving").stdout
            return int(json.loads(out)["nftables"][1]["counter"]["packets"])

        try:
            client = subprocess.Popen(["ip", "netns", "exec", NS, *drop, str(venv / "python"), str(work / "client.py"),
                                       str(data), str(counter_file)], env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True)
            deadline = time.time() + 240
            while client.poll() is None and time.time() < deadline:
                counter_file.write_text(str(read_counter()))
                time.sleep(0.2)
            out, err = client.communicate(timeout=10)
        finally:
            server.terminate()
            try:
                server.wait(15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(5)
        line = next((ln for ln in out.splitlines() if ln.startswith("RESULT ")), None)
        assert line, f"client failed: {err[-2000:]}\n{(work / 'server.log').read_text()[-2000:]}"
        res = json.loads(line[7:])
        print("offline results:", res)
        assert res["control_plane_packets"] == 0, res
        assert res["validate"] in {"valid", "warning"} and res["network_create"] == 201 and res["import"] == 1
        assert res["templates"] >= 9 and res["capabilities"] > 5
        assert res["browser_start"] == "RUNNING"  # Chromium starts without any network
        (Path(__file__).parents[2] / "docs" / "testing").mkdir(exist_ok=True)
        report = Path("/tmp/lds-offline-result.json")
        report.write_text(json.dumps(res, indent=2))
    finally:
        sh("ip", "netns", "del", NS, check=False)
