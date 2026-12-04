"""The presented OS's TCP SYN (lds.network.tcpfp): the signature table, which profiles get it, validation, the helper's
refusals, the diagnostics row and the Device Lab plan row. On the wire: tests/network/test_tcpfp.py (root)."""

import sys

import pytest

from lds.core.errors import LdsError
from lds.diagnostics.service import tcp_syn_row
from lds.network import tcpfp
from lds.runtime.browser.emulation import tcp_signature
from lds.schemas.environment import BrowserEnvironmentConfig as Env
from lds.services.consistency import Context, validate
from tests.unit.test_devicelab_resolve import doc, host, profile, resolve, rows

UA = {
    "windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0",
    "macos": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0",
    "ios": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)",
    "android": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0",
    "linux": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0",
}
KINDS = {"eol": 0, "nop": 1, "mss": 2, "ws": 3, "sok": 4, "ts": 8}


@pytest.mark.parametrize("key", sorted(tcpfp.SIGNATURES))
def test_each_signature_is_one_claim_with_a_source_per_value(key):
    """The p0f and JA4T strings say the same thing as the values the helper sets, and every value names its source."""
    sig = tcpfp.SIGNATURES[key]
    _ver, ttl, _olen, _mss, wsize, layout, quirks, _pclass = sig["p0f"].split(":")
    window, scale = wsize.split(",")
    ja_window, ja_kinds, ja_mss, ja_scale = sig["ja4t"].split("_")
    assert int(ttl) == sig["ttl"] and "df" in quirks
    assert int(scale) == int(ja_scale) == tcpfp.wscale(key)
    assert int(ja_window) == (65535 // int(ja_mss) * int(ja_mss) if window.startswith("mss*") else int(window))
    opts = [o.split("+")[0] for o in layout.split(",")]
    kinds = [KINDS[o] for o in opts] + [0] * sum(int(o.split("+")[1]) for o in layout.split(",") if "+" in o)
    assert "-".join(map(str, kinds)) == ja_kinds
    assert ("ts" in opts) == sig["timestamps"] and "sok" in opts and "ws" in opts
    assert sig["layout"] == {"mss,sok,ts,nop,ws": 0, "mss,nop,ws,nop,nop,sok": 1}.get(layout, 2)
    assert set(sig["sources"]) == {"ttl", "df", "layout", "window", "wscale", "mss"} | ({"ecn"} if sig.get("ecn") else set())
    assert ("ecn" in quirks.split(",")) == bool(sig.get("ecn")) == (tcpfp.sysctls(key)["net.ipv4.tcp_ecn"] == "1")
    # the clamp caps the scale at the signature's whatever net.core.rmem_max says
    assert tcpfp.route_window(key).bit_length() - 16 == tcpfp.wscale(key)
    assert tcpfp.sysctls(key)["net.ipv4.tcp_timestamps"] == str(int(sig["timestamps"]))


def test_the_presented_os_picks_the_signature():
    assert {os: tcp_signature(Env(user_agent=ua)) for os, ua in UA.items()} == {
        "windows": "windows", "macos": "macos", "ios": "ios", "android": "android-wifi", "linux": None}  # fmt: skip
    cellular = Env(user_agent=UA["android"], connection={"type": "cellular"})
    assert tcp_signature(cellular) == "android-cellular"  # the tcp_rmem Android sets on mobile data
    assert tcp_signature(Env(platform="Win32")) == "windows"


@pytest.mark.parametrize(
    "setting,isolation,kind,helper,mechanism,code",
    [
        ("auto", "os", "wireguard", True, tcpfp.MECHANISM, ""),
        ("auto", "os", "openvpn", True, tcpfp.MECHANISM, ""),
        ("auto", "os", "wireguard", False, "UNSUPPORTED", "tcp_fingerprint_helper"),
        ("auto", "os", "socks5", True, "UNSUPPORTED", "tcp_fingerprint_proxy"),
        ("auto", "process", "http", True, "UNSUPPORTED", "tcp_fingerprint_proxy"),
        ("auto", "process", None, True, "UNSUPPORTED", "tcp_fingerprint_no_isolation"),
        ("auto", "process", "direct", True, "UNSUPPORTED", "tcp_fingerprint_no_isolation"),
        ("auto", "os", None, True, "NONE (no network: nothing leaves the namespace)", ""),
        ("host", "os", "wireguard", True, "NONE (this host's Linux SYN)", "tcp_fingerprint_host"),
    ],
)
def test_where_lds_controls_the_stack_that_talks_to_the_site(setting, isolation, kind, helper, mechanism, code):
    assert tcpfp.plan("windows", setting, isolation, kind, helper) == (mechanism, code)
    linux = ("UNSUPPORTED", "tcp_fingerprint_proxy") if kind in tcpfp.PROXY_KINDS else ("NATIVE", "")
    assert tcpfp.plan(None, setting, isolation, kind, helper) == linux  # Linux shows Linux, except via a proxy


def test_validation_rows_say_applied_or_why_not():
    env = Env(user_agent=UA["macos"])

    def check(**kw):
        r = validate(env, Context(runtime="chromium", build_version="157.0.8103.78", host="linux", **kw))  # Linux's SYN
        return r.params["tcp_fingerprint"], r.accuracy.get("tcp_fingerprint"), {
            i["code"]: i for i in r.issues if i["field"] == "environment.tcp_fingerprint"}

    mech, acc, issues = check(isolation="os", network_kind="wireguard", os_isolation_available=True,
                              tcp_fingerprint_available=True)  # fmt: skip
    assert (mech, acc, issues) == (tcpfp.MECHANISM, "class", {})
    mech, acc, issues = check(isolation="process", network_kind="socks5")
    assert mech == "UNSUPPORTED" and acc is None and issues["tcp_fingerprint_proxy"]["level"] == "info"
    assert "proxy server's TCP SYN" in issues["tcp_fingerprint_proxy"]["message"]
    mech, _acc, issues = check(isolation="process")
    assert issues["tcp_fingerprint_no_isolation"]["level"] == "warning"
    assert "macOS" in issues["tcp_fingerprint_no_isolation"]["message"]
    host_env = env.model_copy(update={"tcp_fingerprint": "host"})
    r = validate(host_env, Context(runtime="chromium", isolation="os", build_version="157.0.8103.78",
                                   network_kind="wireguard", os_isolation_available=True))  # fmt: skip
    assert r.params["tcp_fingerprint"].startswith("NONE") and "tcp_fingerprint" not in r.accuracy
    assert "tcp_fingerprint_host" in {i["code"] for i in r.issues}


@pytest.mark.skipif(sys.platform == "win32", reason="lds-helper and its network namespaces are Linux's")
def test_the_helper_takes_only_a_known_signature_on_a_tunnel(tmp_path):
    from lds.helper.server import Helper, HelperConfig  # grp and pwd: POSIX only

    helper = Helper(HelperConfig(state_dir=tmp_path))
    pid = "00000000-0000-4000-8000-000000000001"
    for kind, fp in (("wireguard", "beos"), ("proxy", "windows"), ("none", "macos"), ("wireguard", ["windows"])):
        with pytest.raises((LdsError, TypeError)):
            helper.netns_prepare(0, 0, {"profile_id": pid, "kind": kind, "tcp_fingerprint": fp})
    assert not helper.sessions  # refused before any namespace exists


def test_diagnostics_state_the_syn_lds_set():
    applied = {"namespace": {"tcp_fingerprint": {"label": "Windows 10/11", "interface": "lw0", **{
        k: tcpfp.SIGNATURES["windows"][k] for k in ("p0f", "ja4t")}}}}  # fmt: skip
    row = tcp_syn_row(applied, tcpfp.MECHANISM)
    assert row["expected"] == tcpfp.SIGNATURES["windows"]["p0f"] and row["result"] == "unverified"
    assert row["observed"] is None and "p0f or JA4T echo" in row["note"]
    assert tcp_syn_row({"level": "process"}, "UNSUPPORTED")["result"] == "not_configured"
    # tcp_ip-1: the row names whose SYN leaves: this host's own stack, or the proxy server's
    assert "this host's Windows SYN" in tcp_syn_row(None, "NATIVE", "windows", "direct")["note"]
    assert "the proxy server's SYN" in tcp_syn_row(None, "UNSUPPORTED", "windows", "socks5")["note"]


def test_device_lab_plans_the_presented_os_syn_as_info():
    row = rows(resolve(profile(), {"s1": doc("windows_chrome_nvidia")}, host()))[tcpfp.PARAMETER]
    assert row.plan == "INFO" and row.requested["os"] == "windows" and row.accuracy == "class"
    assert "WireGuard or OpenVPN" in row.reason and row.mechanism == tcpfp.MECHANISM


def test_the_host_os_decides_whose_syn_leaves_without_os_isolation():
    """tcp_ip-1: a Windows profile on a Windows host sends Windows' own SYN (no false 'Linux SYN' warning); a Linux or
    macOS profile there gets a Windows SYN, and the texts name the host's stack."""
    assert tcpfp.plan("windows", "auto", "process", "direct", False, "windows") == ("NATIVE", "")
    assert tcpfp.plan("ios", "auto", "process", None, False, "macos") == ("NATIVE", "")  # one Apple stack
    assert tcpfp.plan(None, "auto", "process", None, False, "windows") == ("UNSUPPORTED", "tcp_fingerprint_no_isolation")
    assert tcpfp.plan("macos", "host", "process", None, False, "windows") == (
        "NONE (this host's Windows SYN)", "tcp_fingerprint_host")  # fmt: skip
    # through a proxy the site sees the proxy server's SYN, also for the host's own OS (a Linux-like p0f
    # signature for a Windows profile on a Windows host through a residential proxy)
    for key, os_name in (("windows", "windows"), ("ios", "macos"), ("macos", "macos"), (None, "linux")):
        for kind in sorted(tcpfp.PROXY_KINDS):
            for setting in ("auto", "host"):
                assert tcpfp.plan(key, setting, "process", kind, True, os_name) == (
                    "UNSUPPORTED", "tcp_fingerprint_proxy"), (key, os_name, kind, setting)  # fmt: skip
    linux = validate(Env(user_agent=UA["linux"]), Context(runtime="chromium", isolation="process", build_version="158.0.8127.88",
                                                          host="windows"))  # fmt: skip
    text = next(i["message"] for i in linux.issues if i["code"] == "tcp_fingerprint_no_isolation")
    assert "a Windows SYN while it presents Linux" in text
    own = validate(Env(user_agent=UA["windows"]), Context(runtime="chromium", isolation="process", build_version="158.0.8127.88",
                                                          host="windows"))  # fmt: skip
    assert own.params["tcp_fingerprint"] == "NATIVE" and not any(i["code"].startswith("tcp_") for i in own.issues)


def test_an_android_wifi_profile_takes_the_vendors_window_scale():
    env = Env(user_agent=UA["android"], tcp_window_scale=10)
    assert tcp_signature(env) == "android-wifi-10" and tcpfp.wscale("android-wifi-10") == 10
    assert tcpfp.SIGNATURES["android-wifi-10"]["ja4t"] == "65535_2-4-8-1-3_1460_10"  # the Samsung A37's
    assert tcp_signature(env.model_copy(update={"tcp_window_scale": 9})) == "android-wifi-9"
    assert tcp_signature(env.model_copy(update={"tcp_window_scale": 8})) == "android-wifi"
    cellular = Env(user_agent=UA["android"], tcp_window_scale=10, connection={"type": "cellular"})
    assert tcp_signature(cellular) == "android-cellular"  # mobile data: the carrier's buffers, not the vendor's
    assert tcp_signature(Env(user_agent=UA["windows"], tcp_window_scale=10)) == "windows"
