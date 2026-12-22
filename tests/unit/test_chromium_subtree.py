"""The Chromium patches WebKit uses for its pinned Dawn and SwiftShader sources."""

import subprocess
import sys
from pathlib import Path

NATIVE = Path(__file__).resolve().parents[2] / "native"


def extract(directory, pattern):
    patches = sorted((NATIVE / "chromium/patches").glob(pattern))
    return subprocess.check_output(
        [sys.executable, NATIVE / "webkit/subtree.py", f"third_party/{directory}", *patches], text=True
    )


def test_webkit_uses_dawns_swiftshader_changes_without_chromiums_dawn_limits():
    dawn = extract("dawn", "*-lds-swiftshader-*.patch")
    files = {line.removeprefix("+++ b/") for line in dawn.splitlines() if line.startswith("+++ ")}
    assert {"src/dawn/native/vulkan/DeviceVk.cpp", "src/dawn/native/vulkan/PhysicalDeviceVk.cpp"} <= files
    assert all(name.startswith("src/") for name in files), files  # Dawn's own tree, nothing of Chromium's
    assert "IsSwiftshader() && LdsSwiftShaderPrimitiveId()" in dawn
    assert "LDS_DAWN_LIMITS" not in dawn and "LDS-Features:" not in dawn


def test_webkit_takes_swiftshader_changes_from_the_whole_series_in_order():
    swift = extract("swiftshader", "*.patch")
    assert swift.index("+++ b/src/Device/Config.hpp") < swift.index("+++ b/src/Pipeline/PixelProgram.cpp")
    assert "LDS_SWIFTSHADER_LIMITS" in swift and "LDS_SWIFTSHADER_EXT" in swift
    assert "a/third_party/swiftshader/" not in swift and "b/third_party/swiftshader/" not in swift
    assert "+++ b/src/dawn/" not in swift and "LDS-Features:" not in swift
