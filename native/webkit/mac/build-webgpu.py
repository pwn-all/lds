"""WebGPU's and WebGL's native parts for the Cocoa port (the series' 0067-0071 with mac 0020 and 0021), as
build.sh and win/build-webgpu.py build them for the GTK and Windows prefixes: the same pins and patches (win/
build-webgpu.py's helpers), built for arm64 with Xcode's clang:

- Dawn: a static libwebgpu_dawn.a (Vulkan and Null backends, Tint; no Metal backend, so no GPU of this Mac is used) in
  DEPS/dawn/sdk, which mac 0021 links into WebCore, with mac/dawn's patch (the loader's drivers on macOS too);
- SwiftShader: libvk_swiftshader.dylib with the LDS Chromium series' and native/webkit/swiftshader's changes, its
  Reactor on LLVM (Subzero has no arm64 target; Chromium's macOS arm64 SwiftShader is LLVM's too) with mac/swiftshader's
  patch (MulAdd unfused, as Subzero's: the same shader bits as the other hosts), and its ICD manifest;
- the Khronos Vulkan loader at Dawn's DEPS commit, as libvulkan.dylib: ANGLE and Dawn open the one beside their module
  (Frameworks/; Dawn: mac 0021's search path), so no loader of this Mac comes in between;
- ANGLE's Vulkan backend (0071's lists) as a static library from the WebKit tree's ANGLE (SRC, the series applied),
  with the defines and flags the tree's Xcode project gives ANGLE (angle-vulkan/CMakeLists.txt), which mac 0020 links
  into libANGLE-shared.dylib.

The prefix's part is staged in DEPS/webgpu-root as manifest.py copies it into Frameworks/ (libvulkan.dylib,
swiftshader/, the licences, webgpu.json). A part is rebuilt when its pins, the patches or this file change (a stamp);
the ANGLE library is ninja's, which follows the tree.

    python3 build-webgpu.py SRC [DEPS] [JOBS]   (SRC the WebKit tree; DEPS default ~/wk-deps; JOBS 6, under nice:
                                                 more set the Mac's watchdog off)
"""

import importlib.util
import json
import os
import platform
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBKIT = HERE.parent
_spec = importlib.util.spec_from_file_location("lds_win_webgpu", WEBKIT / "win" / "build-webgpu.py")
win = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(win)

# this macOS, as build-webkit builds for it (the ANGLE library must match the Xcode half); MACOSX_DEPLOYMENT_TARGET, as
# passed to build-webkit, builds for an older macOS (Mac build 23: 26.0 on a 27.2 host)
ARM = (
    "-DCMAKE_BUILD_TYPE=Release",
    "-DCMAKE_OSX_ARCHITECTURES=arm64",
    "-DCMAKE_OSX_DEPLOYMENT_TARGET="
    + (os.environ.get("MACOSX_DEPLOYMENT_TARGET") or ".".join(platform.mac_ver()[0].split(".")[:2])),
)
HIDDEN = (
    "-DCMAKE_C_VISIBILITY_PRESET=hidden",
    "-DCMAKE_CXX_VISIBILITY_PRESET=hidden",
    "-DCMAKE_VISIBILITY_INLINES_HIDDEN=ON",
)  # linked into WebCore: nothing of Dawn's exported from it


def nice(*argv, **kw) -> None:
    win.run("nice", "-n", "10", *argv, **kw)


def mark(*parts) -> str:
    return win.stamp(*parts, (HERE / "build-webgpu.py").read_text())  # its options (win/build-webgpu.py's rule)


def dawn(deps: Path, p: dict, jobs: int) -> None:
    root = deps / "dawn"
    mine = sorted(HERE.glob("dawn/*.patch"))  # this port's (the Vulkan loader's driver on macOS), after the shared ones
    stamp = mark(p["dawn"], p["dawn_deps"], [f.read_text(encoding="utf-8") for f in mine])
    if win.fresh(root, stamp):
        return
    shutil.rmtree(root, ignore_errors=True)
    src = root / "src"
    win.archive(*p["dawn"], src)
    for directory, repo, commit, sha in p["dawn_deps"]:
        win.archive(repo, commit, sha, src / directory)
    win.apply(src, win.series("third_party/dawn", sorted(win.CHROMIUM.glob("*-lds-swiftshader-*.patch"))))
    for patch in [*sorted(WEBKIT.glob("dawn/*.patch")), *mine]:
        win.apply(src, patch.read_text(encoding="utf-8"))
    py = root / "py"
    win.run(sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--target", py, *win.JINJA)
    win.run("cmake", "-G", "Ninja", "-S", src, "-B", root / "build", *ARM, *HIDDEN,
            f"-DCMAKE_INSTALL_PREFIX={root / 'sdk'}", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
            "-DDAWN_ENABLE_INSTALL=ON", "-DDAWN_BUILD_MONOLITHIC_LIBRARY=STATIC", "-DBUILD_SHARED_LIBS=OFF",
            "-DDAWN_BUILD_SAMPLES=OFF", "-DDAWN_BUILD_TESTS=OFF", "-DDAWN_BUILD_PROTOBUF=OFF",
            "-DTINT_BUILD_TESTS=OFF", "-DTINT_BUILD_CMD_TOOLS=OFF", "-DTINT_BUILD_IR_BINARY=OFF", "-DDAWN_USE_GLFW=OFF",
            "-DDAWN_ENABLE_DESKTOP_GL=OFF", "-DDAWN_ENABLE_OPENGLES=OFF", "-DDAWN_ENABLE_NULL=ON",
            "-DDAWN_ENABLE_VULKAN=ON", "-DDAWN_ENABLE_METAL=OFF", "-DDAWN_USE_X11=OFF", "-DDAWN_USE_WAYLAND=OFF",
            "-DTINT_BUILD_GLSL_WRITER=OFF", "-DTINT_BUILD_GLSL_VALIDATOR=OFF", "-DTINT_BUILD_HLSL_WRITER=OFF",
            "-DTINT_BUILD_MSL_WRITER=OFF", "-DTINT_BUILD_SPV_READER=OFF", "-DDAWN_ENABLE_SPIRV_VALIDATION=OFF",
            f"-DDAWN_JINJA2_DIR={py / 'jinja2'}", f"-DDAWN_MARKUPSAFE_DIR={py / 'markupsafe'}")  # fmt: skip
    nice("ninja", "-C", root / "build", "-j", jobs)
    win.run("cmake", "--install", root / "build")
    (root / ".done").write_text(stamp)


def swiftshader(deps: Path, p: dict, jobs: int) -> Path:
    root = deps / "swiftshader"
    mine = sorted(HERE.glob("swiftshader/*.patch"))  # this port's (LLVM's MulAdd as Subzero's), after the shared ones
    stamp = mark(p["swiftshader"], [f.read_text(encoding="utf-8") for f in mine])
    if not win.fresh(root, stamp):
        shutil.rmtree(root, ignore_errors=True)
        src = root / "src"
        win.archive(*p["swiftshader"], src)
        win.apply(src, win.series("third_party/swiftshader", sorted(win.CHROMIUM.glob("*.patch"))))
        for patch in [*sorted(WEBKIT.glob("swiftshader/*.patch")), *mine]:
            win.apply(src, patch.read_text(encoding="utf-8"))
        win.run("cmake", "-G", "Ninja", "-S", src, "-B", root / "build", *ARM, "-DSWIFTSHADER_BUILD_VULKAN=ON",
                "-DSWIFTSHADER_BUILD_PVR=OFF", "-DSWIFTSHADER_BUILD_TESTS=OFF", "-DSWIFTSHADER_BUILD_BENCHMARKS=OFF",
                "-DSWIFTSHADER_WARNINGS_AS_ERRORS=OFF", "-DREACTOR_BACKEND=LLVM", "-DSWIFTSHADER_ENABLE_ASTC=ON",
                "-DCMAKE_CXX_FLAGS=-DSWIFTSHADER_LEGACY_PRECISION=true -DSWIFTSHADER_ZERO_INITIALIZE_DEVICE_MEMORY "
                "-DSWIFTSHADER_HIGH_PRECISION_FILTERING")  # fmt: skip
        nice("ninja", "-C", root / "build", "-j", jobs, "vk_swiftshader")
        (root / ".done").write_text(stamp)
    return min((root / "build").rglob("libvk_swiftshader.dylib"), key=lambda d: len(d.parts))


def loader(deps: Path, p: dict, jobs: int) -> Path:
    root = deps / "vulkan-loader"
    headers = deps / "dawn" / "src" / "third_party" / "vulkan-headers" / "src"  # Dawn's (1.4.368)
    stamp = mark(p["loader"], [d for d in p["dawn_deps"] if "vulkan-headers" in d[0]])
    if not win.fresh(root, stamp):
        shutil.rmtree(root, ignore_errors=True)
        win.archive(*p["loader"], root / "src")
        win.run("cmake", "-G", "Ninja", "-S", headers, "-B", root / "headers-build", *ARM,
                f"-DCMAKE_INSTALL_PREFIX={root / 'headers'}")  # fmt: skip
        win.run("cmake", "--install", root / "headers-build")
        win.run("cmake", "-G", "Ninja", "-S", root / "src", "-B", root / "build", *ARM,
                f"-DCMAKE_PREFIX_PATH={root / 'headers'}", "-DBUILD_TESTS=OFF", "-DUPDATE_DEPS=OFF",
                "-DBUILD_WERROR=OFF")  # fmt: skip
        nice("ninja", "-C", root / "build", "-j", jobs)
        (root / ".done").write_text(stamp)
    return next(f for f in (root / "build" / "loader").glob("libvulkan.1.*.dylib") if not f.is_symlink())


def angle(deps: Path, p: dict, src: Path, jobs: int) -> Path:
    """DEPS/angle-vulkan/lib/libangle_vulkan_lds.a: ANGLE's Vulkan backend of the WebKit tree SRC (angle-vulkan/)."""
    root = win.angle_vulkan(deps, p)  # the Vulkan headers, SPIR-V headers and VMA (build.sh's pins)
    angle_src = src / "Source" / "ThirdParty" / "ANGLE"
    if not (angle_src / "Vulkan.cmake").is_file():
        raise SystemExit(f"{angle_src} has no Vulkan.cmake: apply the series (0071) first")
    build = root / "build"
    win.run("cmake", "-G", "Ninja", "-S", HERE / "angle-vulkan", "-B", build, *ARM, f"-DANGLE_SRC={angle_src}",
            f"-DLDS_ANGLE_VULKAN_DIR={root}")  # fmt: skip
    nice("ninja", "-C", build, "-j", jobs)
    (root / "lib").mkdir(exist_ok=True)
    out = root / "lib" / "libangle_vulkan_lds.a"
    shutil.copy2(build / "libangle_vulkan_lds.a", out)
    return out


def stage(deps: Path, p: dict, swiftshader_lib: Path, loader_lib: Path) -> Path:
    """DEPS/webgpu-root: what the prefix's Frameworks/ carries for WebGPU and WebGL (manifest.py copies it)."""
    out = deps / "webgpu-root"
    shutil.rmtree(out, ignore_errors=True)
    (out / "swiftshader").mkdir(parents=True)
    shutil.copy2(swiftshader_lib, out / "swiftshader" / "libvk_swiftshader.dylib")
    # the loader takes library_path relative to the manifest (build.sh's swiftshader_install)
    icd = {"file_format_version": "1.0.0", "ICD": {"library_path": "./libvk_swiftshader.dylib", "api_version": "1.0.5"}}
    (out / "swiftshader" / "vk_swiftshader_icd.json").write_text(json.dumps(icd) + "\n")
    shutil.copy2(loader_lib, out / "libvulkan.dylib")  # the name ANGLE and Dawn open first
    for name, licence in (("dawn", deps / "dawn" / "src" / "LICENSE"),
                          ("swiftshader", deps / "swiftshader" / "src" / "LICENSE.txt"),
                          ("vulkan-loader", deps / "vulkan-loader" / "src" / "LICENSE.txt")):  # fmt: skip
        (out / "licenses" / name).mkdir(parents=True)
        shutil.copy2(licence, out / "licenses" / name / "LICENSE")
    info = {"dawn": p["dawn"][1], "swiftshader": p["swiftshader"][1], "vulkan_loader": p["loader"][1]}
    (out / "webgpu.json").write_text(json.dumps(info, indent=2) + "\n")
    return out


def main(src: Path, deps: Path, jobs: int) -> None:
    p = win.pins()
    deps.mkdir(parents=True, exist_ok=True)
    angle(deps, p, src, jobs)
    dawn(deps, p, jobs)
    out = stage(deps, p, swiftshader(deps, p, jobs), loader(deps, p, jobs))
    print(
        f"Dawn {p['dawn'][1][:12]} in {deps / 'dawn' / 'sdk'}, ANGLE's Vulkan backend in "
        f"{deps / 'angle-vulkan' / 'lib'}; SwiftShader {p['swiftshader'][1][:12]} and the Vulkan loader "
        f"{p['loader'][1][:12]} staged in {out}"
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(
        Path(sys.argv[1]).expanduser(),
        Path(sys.argv[2] if len(sys.argv) > 2 else "~/wk-deps").expanduser(),
        int(sys.argv[3]) if len(sys.argv) > 3 else 6,
    )
