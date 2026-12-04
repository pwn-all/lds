"""Device Lab: capture real devices into immutable snapshots, build configuration profiles from them, apply what
this host really can, and say what it cannot."""

from __future__ import annotations

import asyncio
import shutil
from typing import Any

from lds.devicelab import fonts, tls
from lds.devicelab.fonts import FontLibrary
from lds.devicelab.lan import LanCapture
from lds.devicelab.portability import Portability
from lds.devicelab.profiles import LabProfiles
from lds.devicelab.registry import Registry
from lds.devicelab.resolve import HostInfo
from lds.devicelab.sessions import Sessions
from lds.models.orm import Profile
from lds.platform import cpu_quota
from lds.runtime import tls_proxy, webkit
from lds.runtime.browser import android_fonts, discovery
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.consistency import host_os


class DeviceLab:
    """c.extras["device_lab"]."""

    def __init__(self, c: Any) -> None:
        self.c = c
        self.fonts = FontLibrary(c.settings.data_dir)
        self.lan = LanCapture(c)
        self.registry = Registry(c, self)
        self.profiles = LabProfiles(c, self)
        self.portability = Portability(c, self)
        self.sessions = Sessions(c, self)

    @property
    def webgl_host(self) -> dict[str, dict[str, Any]]:
        """WebGL the host itself showed, per build id (keys like the snapshot's: "webgl.extensions", "webgl2.limits",
        ...; the registration probe's "gpu.*"), kept on disk by the browser manager (gpu.Baselines). Sessions set it
        after a verification run without WebGL restrictions. Missing: unknown, so no row compares against the host."""
        return self.c.browsers.gpu.data  # type: ignore[no-any-return]

    def set_webgl_host(self, build_id: str, seen: dict[str, Any], context: str | None = None) -> None:
        """`seen` for `context` where its probe ran (gpu.Baselines.get: that context's own values), else the build's."""
        b = self.c.browsers.gpu
        probed = bool(context) and "gpu.hardware" in (b.context(build_id, context) or {})
        b.update(build_id, seen, context if probed else None)

    async def host_info(
        self, build_id: str | None = None, probe: bool = False, env: BrowserEnvironmentConfig | None = None
    ) -> HostInfo:
        """The host a session would run on: the build a new browser profile gets (or `build_id`). `probe`: a session's
        plan, which waits for the GPU probe of the launch context it starts in when that has none for this binary yet
        (BrowserManager.host_gpu), so WebGL auto and the masked bucket are not planned without the host's GPU. `env`:
        the session's environment where its display differs (headless_fallback: headless on a desktop)."""
        build = await self.c.browsers.resolve_build(Profile(browser_build_id=build_id))
        ctx, desk = self.c.browsers.launch_context(env)
        webgl_host = None
        if build and probe and not discovery.refusal(build.lds_patch):  # never run an unverified binary to probe it
            webgl_host = await self.c.browsers.host_gpu(build, ctx, desk)
        elif build:
            webgl_host = self.c.browsers.gpu.get(build.id, ctx)
        osn = host_os()
        quota, why = cpu_quota.status()
        # a closed per-session font set: fontconfig on Linux; elsewhere the LDS Chromium's (win-0033, mac-0033: feature
        # font_platform) and the LDS WebKit's on Windows (win/0021, its library)
        webkit_fontconfig = await asyncio.to_thread(webkit.windows_fontconfig)
        build_features = ((build and build.lds_patch) or {}).get("features", [])
        chromium_fontconfig = osn == "linux" or "font_platform" in build_features
        closed_fonts = chromium_fontconfig or webkit_fontconfig
        return HostInfo(
            host_os=osn,
            build={
                "id": build.id,
                "version": build.version,
                "major": build.major,
                "features": sorted((build.lds_patch or {}).get("features", [])),
                # the Blink runtime features stable per platform (build.sh): the presented platform's API set
                "blink_features": (build.lds_patch or {}).get("blink_features"),
                "unverified": discovery.refusal(build.lds_patch),  # why LDS does not run it (stock, unverified)
            }
            if build
            else None,
            pulseaudio=osn == "linux" and shutil.which("pulseaudio") is not None,
            font_families=await self.fonts.available_families() if closed_fonts else set(),
            font_hashes=await self.fonts.hashes(),
            script_fonts=await self.fonts.script_fonts() if closed_fonts else {},
            library_families=await self.fonts.library_families() if closed_fonts else set(),
            library_scripts=await self.fonts.script_fonts(library_only=True) if closed_fonts else {},
            platform_fonts=await self._platform_fonts() if closed_fonts else {},
            android_fonts=(
                await asyncio.to_thread(android_fonts.resolve_all, self.fonts.dir) if chromium_fontconfig else {}
            ),
            chromium_fontconfig=chromium_fontconfig,
            webkit_fontconfig=webkit_fontconfig,
            # in the launch context a session would start in now (manager.gpu_context: its own GPU, or none)
            webgl_host=webgl_host,
            webkit=await asyncio.to_thread(webkit.available),  # cached; the first call starts the system python
            webkit_reason="" if webkit.available() else webkit.status()[1],
            webkit_features=webkit.features(),
            cpu_quota=quota,
            cpu_quota_reason="" if quota else why,
            tls=tls_proxy.available(),
            tls_reason="" if tls_proxy.available() else tls.NEEDS,
        )

    async def _platform_fonts(self) -> dict[str, dict[str, Any]]:
        """HostInfo.platform_fonts: each OS's view of the font library, while a file of it has a platform."""
        tagged = await asyncio.to_thread(fonts.platforms, self.fonts.dir)
        if not any(plat for plat, _how in tagged.values()):
            return {}
        return {
            plat: {
                "font_families": await self.fonts.available_families(plat),
                "script_fonts": await self.fonts.script_fonts(platform=plat),
                "library_families": await self.fonts.library_families(plat),
                "library_scripts": await self.fonts.script_fonts(library_only=True, platform=plat),
            }
            for plat in fonts.PLATFORMS
        }

    async def start_service(self) -> None:
        await self.registry.revalidate_stale()  # stored reports of an older validator (stored data migrated)
        await self.profiles.revalidate_stale()  # and of the lab profiles (the platform rule)
        await self.sessions.recover()
        self.sessions.start_watching()

    async def stop_service(self) -> None:
        await self.sessions.close()
        await self.lan.stop()
