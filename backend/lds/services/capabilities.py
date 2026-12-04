"""CapabilityReport: what works on this machine right now, and why not when it does not."""

from __future__ import annotations

import shutil
import sys
from typing import Any

from lds.automation.wasm import unavailable as wasm_unavailable
from lds.media import ffmpeg_tool
from lds.runtime.browser import discovery
from lds.services.consistency import NO_BUILD, host_os


def cap(feature: str, status: str, backend: str, reason: str = "", **extra: Any) -> dict[str, Any]:
    return {"feature": feature, "status": status, "backend": backend, "reason": reason, **extra}


async def capability_report(c: Any) -> dict[str, Any]:
    host = host_os()
    available = [b for b in await c.browsers.list_builds() if b.available]
    builds = [b for b in available if not discovery.refusal(b.lds_patch)]  # the only builds LDS runs
    refused = "; ".join(f"{b.name}: {discovery.refusal(b.lds_patch)}" for b in available if b not in builds)
    no_build = NO_BUILD + (f"; not run: {refused}" if refused else "")
    patched = [b for b in available if b.lds_patch]  # engine age: every LDS build, verified or not
    udp_relay = any("udp_relay" in b.lds_patch.get("features", []) for b in builds)
    live = any("audio_live" in b.lds_patch.get("features", []) for b in builds)  # patch 0068: no PulseAudio
    caps = [
        cap(
            "browser.profiles",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "verified LDS Chromium (lds-build.json names the binary's SHA-256), one user-data-dir and runtime host "
            "per profile",
            f"not run: {refused}" if builds and refused else "" if builds else no_build,
        ),
        cap(
            "browser.emulation.cdp",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "DevTools: none for profile values (every value is a launch switch; CPU throttling is patch 0070); the "
            "pipe serves automation and the control plane only",
        ),
        cap(
            "browser.emulation.native",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "LDS patch switches (--lds-*) of a verified LDS Chromium",
            "" if builds else no_build,
        ),
        cap(
            "browser.automation.tools",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "Scoped REST tools and MCP for Chromium profiles with Automation enabled",
            "" if builds else no_build,
        ),
        cap("browser.live_view", "AVAILABLE" if builds else "UNAVAILABLE", "CDP screencast + input"),
        cap(
            "browser.cdp_relay",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "authenticated WebSocket relay over the runtime's DevTools pipe (no debugging port)",
        ),
        cap(
            "automation.wasm",
            "UNAVAILABLE" if (no_wasm := wasm_unavailable()) else "AVAILABLE",
            "WASM flow steps: WASI preview 1 modules in a wasmtime sandbox (no files, network, environment or page; "
            "fuel, 64 MiB memory, 10 s, 1 MiB stdout) that read JSON and propose steps",
            no_wasm,
        ),
        cap(
            "browser.virtual_display",
            "AVAILABLE" if shutil.which("Xvfb") else "UNAVAILABLE",
            "an LDS-managed Xvfb per profile run on a machine without a display: Chromium runs headed on it",
            ""
            if shutil.which("Xvfb")
            else "install Xvfb (apt install xvfb): without a display, profiles run headless "
            "(HeadlessChrome in the User-Agent without patch 0080, an 800x600 screen unless the profile sets them)",
        ),
        cap("network.proxy_mode", "AVAILABLE", "LDS SOCKS5 gateway: http, https, socks4, socks4a, socks5, ssh"),
        cap("network.socks5_udp_associate", "AVAILABLE", "RFC 1928 UDP ASSOCIATE client (tests, diagnostics)"),
        cap(
            "network.webrtc_udp_proxy_mode",
            "AVAILABLE" if udp_relay else "UNAVAILABLE",
            "LDS-patched Chromium: WebRTC UDP through the profile's SOCKS5 proxy (UDP ASSOCIATE); other proxy and SSH "
            "networks: names through the proxy and no WebRTC UDP whatever the prefs (resolve only)",
            "" if udp_relay else "needs an LDS-patched build (native/chromium); else proxy mode disables WebRTC UDP",
        ),
        cap(
            "network.local_destinations_refused",
            "AVAILABLE",
            "profile gateways and WebKit TLS routes refuse this host's loopback, link-local and private destinations "
            "(direct networks, proxy or SSH servers on this host or its LAN); UDP relays drop them through any proxy "
            "(Settings → Network, block_local_destinations)",
        ),
        cap(
            "network.dns_in_proxy_mode",
            "AVAILABLE",
            "proxy mode: Local State dns_over_https.mode=off and --host-resolver-rules (NATIVE), --lds-proxy-locked "
            "with a build listing proxy_locked",
        ),
        *(
            cap(
                f"browser.privacy.{feature}",
                "AVAILABLE"
                if (ok := any(feature in b.lds_patch.get("features", []) for b in builds))
                else "UNAVAILABLE",
                backend,
                "" if ok else f"needs an LDS-patched build with the feature {feature} (native/chromium)",
            )
            for feature, backend in (
                ("webrtc_off", "LDS patch 0009: RTCPeerConnection is not exposed (webrtc_policy off)"),
                ("battery_fixed", "LDS patch 0009: Battery Status of a device plugged in and fully charged"),
                ("strip_tracking_params", "LDS patch 0010: tracking query parameters off top-level navigations"),
                (
                    "webgpu_adapter_masked",
                    "LDS patch 0011: --lds-webgpu-masked, GPUAdapterInfo emptied for a masked profile on a machine "
                    "with no bucket (WEBGL_debug_renderer_info removed there too)",
                ),
                (
                    "webgl_identity_debug_shaders",
                    "LDS patch 0006: WEBGL_debug_shaders stays offered with the strings of GPU identity masked "
                    "(generalised bucket), as Chrome offers it",
                ),
                (
                    "angle_shader_output",
                    "LDS patch 0026: --lds-angle-shader-output, getTranslatedShaderSource in the language of a GPU "
                    "identity's backend (HLSL, MSL, ESSL), from ANGLE's own translator for it",
                ),
                (
                    "webgpu_software",
                    "LDS patch 0028: --lds-webgpu-software, SwiftShader's Vulkan adapter for WebGPU at Chromium's safe "
                    "level on a machine without a GPU",
                ),
                (
                    "webgpu_caps",
                    "LDS patch 0028: --lds-webgpu-caps, the device's WebGPU features (allow-list), limits (lowered in "
                    "Dawn, enforced), preferred canvas format and no fallback adapter",
                ),
                (
                    "swiftshader_render",
                    "LDS patch 0027: --lds-swiftshader-render, SwiftShader's filtering weights and transcendental "
                    "functions with a GPU's precision",
                ),
                (
                    "webgl_identity_caveat",
                    "LDS patch 0006: with a reported GPU on SwiftShader (software rendering), "
                    "failIfMajorPerformanceCaveat "
                    "succeeds and context-creation errors name only the reported strings",
                ),
            )
        ),
        cap(
            "browser.privacy.chromium",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "Chromium's own switches and prefs: WebGPU off (feature WebGPUService), NetworkInformation as 4G "
            "(--force-effective-connection-type), Do Not Track (pref), Global Privacy Control (feature "
            "GlobalPrivacyControlForce, checked with Chromium 157 only)",
        ),
        cap("network.udp_over_http_connect", "UNSUPPORTED", "-", "HTTP CONNECT carries TCP only"),
        cap("network.udp_over_ssh_dynamic", "UNSUPPORTED", "-", "SSH dynamic forwarding carries TCP only"),
        cap(
            "browser.fake_microphone",
            "AVAILABLE" if builds else "UNAVAILABLE",
            "Chromium --use-file-for-fake-audio-capture (WAV)",
            "replaces all capture devices of the profile",
        ),
        cap(
            "media.virtual_microphone",
            "AVAILABLE"
            if ffmpeg_tool() and (live or (shutil.which("pulseaudio") and host == "linux"))
            else "UNAVAILABLE",
            "the engine plays the named microphone (file, tone; a stream from LDS's ring file) and speakers, every OS "
            "(patches 0066, 0068)"
            if live
            else "a PulseAudio server per profile: named microphone (file, stream, tone) and speakers",
            ""
            if ffmpeg_tool() and (live or shutil.which("pulseaudio"))
            else "install ffmpeg"
            if live
            else "install pulseaudio (and ffmpeg)",
        ),
        cap(
            "resources.limits",
            "SOFT",
            "scheduler admission (parallel runtimes, free RAM/disk)",
            "no cgroup enforcement: a running browser can exceed its ram_mb",
        ),
        cap(
            "browser.vm_isolation",
            "NOT IMPLEMENTED",
            "-",
            "browser profiles run on the host; VM isolation is the Android AVD runtime",
        ),
    ]
    ages = [age for b in patched if (age := discovery.build_age_days(b.lds_patch)) is not None]
    if ages:  # offline: the age of the newest LDS build (built_at), not a lookup of the current Chromium stable
        age, limit = min(ages), c.settings.engine_max_age_days
        caps.append(
            cap(
                "browser.engine_age",
                "OUTDATED" if age > limit else "AVAILABLE",
                f"newest LDS Chromium build: built {age} days ago",
                f"older than engine_max_age_days ({limit}): rebuild the patches on the current Chromium stable and "
                "rerun the A/B/C acceptance (native/chromium/README.md, Updates)"
                if age > limit
                else f"within engine_max_age_days ({limit})",
            )
        )
    if report := discovery.latest_candidate(c.settings.autobuild_state_dir, [b.lds_patch for b in builds]):
        caps.append(
            cap(
                "browser.engine_candidate",
                "AVAILABLE" if report["status"] == "accepted" else "UNAVAILABLE",
                f"autobuild candidate {report['version']} ({report.get('candidate')}): not used by any profile until "
                "switched by hand (native/chromium/README.md, Updates)",
                f"{report['status']}: {report['message']}",
                acceptance=report.get("acceptance"),
            )
        )
    if host != "linux":
        caps.append(
            cap(
                "network.os_isolation",
                "PLATFORM UNSUPPORTED",
                "-",
                "per-profile full-stack isolation needs a "
                + ("WFP driver" if sys.platform == "win32" else "Network Extension")
                + " (not available)",
            )
        )
    for sub in c.extras.values():
        if hasattr(sub, "capabilities"):
            caps.extend(await sub.capabilities())
    return {"host_os": host, "capabilities": caps}
