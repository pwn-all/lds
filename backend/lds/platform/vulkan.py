"""The Vulkan driver a WebKit session's WebGPU loads (native/webkit 0067-0069: Dawn's Vulkan CPU adapter), so the web
process opens no GPU driver of this host: the LDS WebKit prefix's own SwiftShader (lib/swiftshader, build.sh and
win/build-webgpu.py: the same adapter on every host), else on Linux Mesa's lavapipe (a prefix built before it;
mesa-vulkan-drivers: Ubuntu names its ICD lvp_icd.json, Fedora lvp_icd.<arch>.json). WebGL loads the same driver
(native/webkit 0071: ANGLE's Vulkan backend). The loader is the prefix's own too (Linux lib/libvulkan.so.1, Windows
bin/vulkan-1.dll: a stock one ignores VK_DRIVER_FILES in an elevated process; macOS Frameworks/libvulkan.dylib beside
libANGLE-shared, with SwiftShader in Frameworks/swiftshader: mac/build-webgpu.py, mac 0020 and 0021)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ICD_DIR = Path("/usr/share/vulkan/icd.d")
# in the LDS WebKit prefix: build.sh's and win/build-webgpu.py's lib/, mac/build-webgpu.py's Frameworks/ (the GPU
# process's sandbox lets it map only there, mac 0020)
PREFIX_ICD = Path("Frameworks" if sys.platform == "darwin" else "lib", "swiftshader", "vk_swiftshader_icd.json")


def prefix_swiftshader(prefix: Path | None) -> Path | None:
    """The prefix's SwiftShader ICD manifest, None where it has none."""
    icd = prefix / PREFIX_ICD if prefix else None
    return icd if icd and icd.is_file() else None


def software_driver(prefix: Path | None = None) -> dict[str, str]:
    """VK_DRIVER_FILES naming the prefix's SwiftShader, with no implicit layer of this host (overlays, Mesa's device
    selection), else on Linux every lavapipe ICD manifest here (the loader skips another architecture's); {} where
    there is neither."""
    if icd := prefix_swiftshader(prefix):
        return {"VK_DRIVER_FILES": str(icd), "VK_LOADER_LAYERS_DISABLE": "~implicit~"}
    icds = sorted(ICD_DIR.glob("lvp_icd*.json")) if sys.platform.startswith("linux") else []
    return {"VK_DRIVER_FILES": os.pathsep.join(map(str, icds))} if icds else {}
