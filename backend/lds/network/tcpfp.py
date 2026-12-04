"""The TCP SYN of a profile, as the OS it presents sends it.

Passive OS fingerprinting (p0f, JA4T, Zardaxt) reads a client's SYN: initial TTL, DF, window, window scale, MSS, the
TCP options' order and padding, timestamps and SACK. A profile presenting Windows, macOS, iOS or Android whose SYN is
Linux's tells a site the device is a Linux machine. LDS controls the TCP stack that talks to the site only where the
profile's traffic leaves through its own network namespace: OS isolation on WireGuard or OpenVPN (the tunnel carries
the profile's own SYN to the exit, which forwards it). There lds-helper sets the namespace's sysctls and a window clamp
on its tunnel routes, so the kernel itself uses the presented OS's TTL, timestamps, window and window scale, and a tc
egress eBPF program (lds/helper/tcpfp.bpf.c) moves the kernel's options into that OS's order and padding.

Through an HTTP, SOCKS or SSH proxy the site sees the proxy server's TCP stack, never this machine's; in process
isolation (a direct network, or a proxy in browser proxy mode) connections leave through this host's stack, which LDS
does not change for one profile. Values are the OS class's (accuracy "class"): a page cannot read its own SYN, so
Device Lab has no capture of the device's.

This module is data only: lds-helper (root) imports it and takes nothing but a signature's name from its callers.
"""

from __future__ import annotations

from typing import Any

P0F = "p0f.fp (github.com/p0f/p0f, p0f 3.09b, [tcp:request])"
JA4T = "FoxIO ja4plus-mapping.csv (github.com/FoxIO-LLC/ja4)"
LINUX = "Linux tcp_options_write(): the kernel's SYN with these sysctls (verified in tests/network/test_tcpfp.py)"
ANDROID_DEVICE = "a Pixel 9a (GrapheneOS, Android 17, Wi-Fi) through the capture page's echo"
DEVICES = (
    "a MacBook Air M4 (macOS 26.7.3: Safari 27.2, Chrome 157) and an iPhone 17e (iOS 27.2.1: Safari, Chrome) through "
    "the capture page's echo (lds.diagnostics.tls_echo)"
)

# Every value with its source. ttl/timestamps/rmem become the namespace's sysctls; the window scale is what the kernel
# derives from rmem[2] (tcp_select_initial_window: ilog2(rmem_max) - 15) under the route clamp lds-helper adds; the
# SYN window is the kernel's own from rmem[1] (half of it, rounded down to the MSS, at most 65535); layout: the
# eBPF program's option order (0: the kernel's own, Android is Linux).
SIGNATURES: dict[str, dict[str, Any]] = {
    "windows": {
        "label": "Windows 10/11",
        "ttl": 128,
        "timestamps": False,
        "rmem": (4096, 131072, 8388608),
        "layout": 1,
        "p0f": "4:128:0:*:mss*44,8:mss,nop,ws,nop,nop,sok:df,id+:0",
        "ja4t": "64240_2-1-3-1-1-4_1460_8",
        "sources": {
            "ttl": f"{P0F}: every s:win signature has initial TTL 128",
            "df": f"{P0F}: quirks df,id+",
            "layout": f"{P0F} 'Windows 7 or 8' mss,nop,ws,nop,nop,sok; {JA4T} 'Windows 10' 2-1-3-1-1-4 (no "
            "timestamps); FoxIO ja4 README 'Windows 11' the same",
            "window": f"{JA4T} 'Windows 10' 64240 at MSS 1460 (44 x MSS); 65340 at MSS 1210 in published JA4T "
            "captures: the largest MSS multiple up to 65535, as Linux's 131072-byte rmem[1] gives",
            "wscale": f"{JA4T} 'Windows 10' window scale 8",
            "mss": "interface MTU - 40 (IPv4) / 60 (IPv6), as every OS: the kernel's own",
        },
    },
    "macos": {
        "label": "macOS",
        "ttl": 64,
        "timestamps": True,
        "rmem": (4096, 262144, 2097152),
        "layout": 2,
        "ecn": True,
        "p0f": "4:64:0:*:65535,6:mss,nop,ws,nop,nop,ts,sok,eol+1:df,ecn:0",
        "ja4t": "65535_2-1-3-1-1-8-4-0-0_1460_6",
        "sources": {
            "ttl": f"{P0F} 'Mac OS X' and 'iOS' signatures: initial TTL 64",
            "df": f"{DEVICES}: DF with IP ID 0 (p0f.fp's df,id+ is of older releases)",
            "ecn": f"{DEVICES}: ECE and CWR on the SYN (ECN requested)",
            "layout": f"{P0F} mss,nop,ws,nop,nop,ts,sok,eol+1; {JA4T} 'Mac OSX/iPhone' 2-1-3-1-1-8-4-0-0",
            "window": f"{P0F} and {JA4T}: 65535",
            "wscale": f"{JA4T} 'Mac OSX/iPhone' window scale 6 (p0f.fp's 1-4 are older releases)",
            "mss": "interface MTU - 40 (IPv4) / 60 (IPv6), as every OS: the kernel's own",
        },
    },
    "android-wifi": {
        "label": "Android on Wi-Fi",
        "ttl": 64,
        "timestamps": True,
        "rmem": (524288, 1048576, 8388608),
        "layout": 0,
        "p0f": "4:64:0:*:65535,8:mss,sok,ts,nop,ws:df,id+:0",
        "ja4t": "65535_2-4-8-1-3_1460_8",
        "sources": {
            "ttl": f"{P0F} 'Linux (Android)': initial TTL 64",
            "df": f"{P0F}: quirks df,id+; {ANDROID_DEVICE}: DF, a nonzero IP ID, no ECN",
            "layout": f"{P0F} 'Linux (Android)' mss,sok,ts,nop,ws: Android's kernel is Linux ({LINUX})",
            "window": "AOSP packages/modules/Wifi ServiceWifiResources config.xml config_wifi_tcp_buffers "
            f"524288,1048576,... (tcp_rmem; ConnectivityService writes it): 65535; {ANDROID_DEVICE}: 65535",
            "wscale": f"{ANDROID_DEVICE}: window scale 8, a tcp_rmem max of 8-16 MiB (8388608 here; AOSP's config "
            "said 2097152, scale 6: Android 17 sends more)",
            "mss": "interface MTU - 40 (IPv4) / 60 (IPv6): the kernel's own",
        },
    },
    "android-cellular": {
        "label": "Android on mobile data",
        "ttl": 64,
        "timestamps": True,
        "rmem": (2097152, 6291456, 16777216),
        "layout": 0,
        "p0f": "4:64:0:*:65535,9:mss,sok,ts,nop,ws:df,id+:0",
        "ja4t": "65535_2-4-8-1-3_1460_9",
        "sources": {
            "ttl": f"{P0F} 'Linux (Android)': initial TTL 64",
            "df": f"{P0F}: quirks df,id+",
            "layout": f"{P0F} 'Linux (Android)' mss,sok,ts,nop,ws: Android's kernel is Linux ({LINUX})",
            "window": "AOSP frameworks/base core/res/res/values/config_telephony.xml config_tcp_buffers "
            "2097152,6291456,16777216 (tcp_rmem): 65535",
            "wscale": "the same tcp_rmem max 16777216: window scale 9 (carriers may override the buffers)",
            "mss": "interface MTU - 40 (IPv4) / 60 (IPv6): the kernel's own",
        },
    },
}
SIGNATURES["ios"] = {**SIGNATURES["macos"], "label": "iOS/iPadOS"}  # one Apple stack (JA4T 'Mac OSX/iPhone')
# Android vendors size tcp_rmem themselves, so the window scale of a Wi-Fi SYN is the device's (the capture page's echo
# saw 8 on a Pixel 9a, 9 on a Xiaomi Redmi Note 17, 10 on a Samsung A37): environment.tcp_window_scale picks these
ANDROID_WSCALE_DEVICES = {
    9: "a Xiaomi Redmi Note 17 5G (Android 16, Chrome 157, Wi-Fi) through the capture page's echo: "
    "65535_2-4-8-1-3_1380_9",
    10: "a Samsung A37 5G (Android 16, Chrome 158 and Samsung Internet 29, Wi-Fi) through the capture page's echo: "
    "65535_2-4-8-1-3_1460_10",
}
for _scale, _device in ANDROID_WSCALE_DEVICES.items():
    _rmem2 = 1 << (_scale + 15)  # the smallest tcp_rmem max the kernel announces this scale for (wscale())
    SIGNATURES[f"android-wifi-{_scale}"] = {
        **SIGNATURES["android-wifi"],
        "label": f"Android on Wi-Fi (window scale {_scale})",
        "rmem": (524288, 1048576, _rmem2),
        "p0f": f"4:64:0:*:65535,{_scale}:mss,sok,ts,nop,ws:df,id+:0",
        "ja4t": f"65535_2-4-8-1-3_1460_{_scale}",
        "sources": {**SIGNATURES["android-wifi"]["sources"], "wscale": f"{_device} (a tcp_rmem max of {_rmem2})"},
    }
PARAMETER = "network.tcp_fingerprint"  # its Device Lab plan row
PLAN_REASON = (
    "{label}'s TCP SYN where the session's traffic leaves through its network namespace: a base profile with OS "
    "isolation on a WireGuard or OpenVPN network (lds-helper's sysctls, route window clamp and tc eBPF; the profile's "
    "validation says whether it applies). Through a proxy the site sees the proxy server's SYN, without OS isolation "
    "this host's own. A page cannot read its own SYN: the capture page's echo shows the device's (browser.tcp_syn)"
)
MECHANISM = "NATIVE (lds-helper: the namespace's sysctls and route window clamp, tc eBPF option layout)"
LIMITS = (
    "the OS class's SYN (an Android profile's window scale may be the device's, environment.tcp_window_scale): its "
    "TTL, DF, ECN request, window, window scale, timestamps, SACK, option layout and, for Apple, IP ID 0; "
    "retransmission timing, the SYN-ACK's handling and the rest of the connection (its IP ID sequence, window growth) "
    "are this host's Linux"
)
# The SYN a host's own TCP stack sends (process isolation, a direct network): the signature it already is
HOST_SIGNATURE: dict[str, str | None] = {"linux": None, "windows": "windows", "macos": "macos"}
HOST_LABEL = {"linux": "Linux", "windows": "Windows", "macos": "macOS"}
PROXY_KINDS = frozenset({"http", "https", "socks4", "socks4a", "socks5", "ssh"})  # a remote server opens the TCP


def label(key: str | None) -> str:
    """The presented OS's name in texts: a signature's, Linux for None."""
    return str(SIGNATURES[key]["label"]) if key else "Linux"


def same_syn(key: str | None, host: str) -> bool:
    """The host's own stack already sends the presented OS's SYN (iOS's is macOS's: one Apple stack)."""
    own = HOST_SIGNATURE.get(host, "?")
    return key == own or (key is not None and own in SIGNATURES and SIGNATURES[key]["p0f"] == SIGNATURES[own]["p0f"])


def wscale(key: str) -> int:
    """The window scale the kernel announces with the signature's tcp_rmem under the route clamp."""
    return int(SIGNATURES[key]["rmem"][2]).bit_length() - 16


def sysctls(key: str) -> dict[str, str]:
    sig = SIGNATURES[key]
    return {
        "net.ipv4.ip_default_ttl": str(sig["ttl"]),
        "net.ipv4.tcp_ecn": "1" if sig.get("ecn") else "2",  # 1: the SYN asks for ECN; 2, Linux's default: answers
        "net.ipv4.tcp_timestamps": str(int(sig["timestamps"])),
        "net.ipv4.tcp_sack": "1",
        "net.ipv4.tcp_window_scaling": "1",
        "net.ipv4.tcp_rmem": " ".join(map(str, sig["rmem"])),
    }


def route_window(key: str) -> int:
    """The `window` metric of the tunnel's routes (RTAX_WINDOW, the socket's window clamp): it caps the window scale
    at the signature's, which net.core.rmem_max (global, not per namespace) would otherwise raise."""
    return (1 << (wscale(key) + 16)) - 1


def plan(
    key: str | None, setting: str, isolation: str, network_kind: str | None, helper: bool, host: str = "linux"
) -> tuple[str, str]:
    """(mechanism, issue code or "") of a profile's SYN: `key` the presented OS's signature (None: Linux),
    `setting` environment.tcp_fingerprint, `helper` lds-helper can apply it (feature tcp_fingerprint), `host` this
    host's OS (consistency.host_os): its own stack's SYN is what leaves without OS isolation."""
    if network_kind in PROXY_KINDS:  # the site sees the proxy server's SYN, whatever this host or the setting sends
        return "UNSUPPORTED", "tcp_fingerprint_proxy"
    if same_syn(key, host) and (isolation != "os" or key is None):
        return "NATIVE", ""  # this host's own SYN is the presented OS's (a Linux profile's namespace is Linux too)
    if setting == "host":
        return f"NONE (this host's {HOST_LABEL.get(host, host)} SYN)", "tcp_fingerprint_host"
    if isolation != "os":
        return "UNSUPPORTED", "tcp_fingerprint_no_isolation"
    if network_kind not in {"wireguard", "openvpn"}:
        return "NONE (no network: nothing leaves the namespace)", ""
    return (MECHANISM, "") if helper else ("UNSUPPORTED", "tcp_fingerprint_helper")


ISSUES = {
    "tcp_fingerprint_host": (
        "info",
        "tcp_fingerprint host: the profile's SYN is this host's {host} one while it presents {label}; passive "
        "fingerprinting (p0f, JA4T) shows the mismatch",
    ),
    "tcp_fingerprint_proxy": (
        "info",
        "through a proxy the site sees the proxy server's TCP SYN, not this machine's: LDS cannot make it {label}'s",
    ),
    "tcp_fingerprint_no_isolation": (
        "warning",
        "without OS isolation the profile's connections leave through this host's TCP stack, a {host} SYN while it "
        "presents {label}; with OS isolation on a WireGuard or OpenVPN network (Linux hosts) LDS sends {label}'s SYN",
    ),
    "tcp_fingerprint_helper": (
        "warning",
        "lds-helper cannot set the SYN of the profile's namespace (it needs tc and clang, and this LDS version's "
        "helper): the tunnel carries a Linux SYN while the profile presents {label}",
    ),
}
