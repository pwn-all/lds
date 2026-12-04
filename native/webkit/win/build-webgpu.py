"""WebGPU's native parts for the Windows port (patches 0067-0069), as build.sh builds them for the GTK
prefix: build.sh's pins (GitHub archives, each SHA-256 checked) and patches, built with clang-cl.

- Dawn: a static webgpu_dawn.lib (Vulkan and Null backends, Tint) in DEPS\\dawn\\sdk, which win/0004 links into WebCore
  (LDS_DAWN_ROOT);
- SwiftShader: vk_swiftshader.dll (Subzero, Chromium's defines) with the LDS Chromium series' and native/webkit/
  swiftshader's changes, and its ICD manifest;
- the Khronos Vulkan loader at Dawn's DEPS commit, as vulkan-1.dll beside WebKit2.dll (Dawn opens the one beside its
  module first), built to read VK_DRIVER_FILES in an elevated process too (LOADER_USE_UNSAFE_FILE_SEARCH): a stock
  loader ignores it there (an administrator's SSH session, a service) and opens the host's GPU drivers, and a Windows
  without a GPU driver has no loader at all.

SwiftShader, the loader and the licences are staged in DEPS\\webgpu-root as the prefix holds them (lib\\swiftshader,
bin\\vulkan-1.dll, share\\*\\LICENSE, webgpu.json), which manifest.py copies (LDS_WEBGPU_ROOT). A part is rebuilt when
its pins, the patches or this file change (a stamp, as build.sh's). Run from a shell with Visual Studio's vcvars64:

    python build-webgpu.py [DEPS] [JOBS]    (DEPS default C:\\wk\\deps, JOBS 16)
"""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBKIT = HERE.parent
CHROMIUM = WEBKIT.parent / "chromium" / "patches"
sys.path.insert(0, str(WEBKIT))
from subtree import subtree  # noqa: E402

JINJA = ("jinja2==3.1.6", "markupsafe==3.0.3")  # Dawn's generators (build.sh: the host's python3-jinja2)
CL = ("-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_C_COMPILER=clang-cl", "-DCMAKE_CXX_COMPILER=clang-cl")


def pins() -> dict:
    """build.sh's Dawn and SwiftShader pins."""
    text = (WEBKIT / "build.sh").read_text(encoding="utf-8")
    block = re.search(r"^DAWN_DEPS=\(.*\n((?:\s+\".*\"\n)+)\)", text, re.M)
    if not block:
        raise SystemExit("build.sh's DAWN_DEPS was not found")

    def one(name: str) -> str:
        return re.search(rf"^{name}=(\w+)$", text, re.M)[1]

    angle = re.search(r"^ANGLE_VK_DEPS=\(\n((?:\s+\".*\"\n)+)\)", text, re.M)
    if not angle:
        raise SystemExit("build.sh's ANGLE_VK_DEPS was not found")
    return {"dawn": ("google/dawn", one("DAWN_COMMIT"), one("DAWN_SHA256")),
            "dawn_deps": [line.strip().strip('"').split() for line in block[1].splitlines()],
            "swiftshader": ("google/swiftshader", one("SWIFTSHADER_COMMIT"), one("SWIFTSHADER_SHA256")),
            "angle_deps": [line.strip().strip('"').split() for line in angle[1].splitlines()],
            "vma": (one("ANGLE_VMA_COMMIT"), one("ANGLE_VMA_SHA256")),
            # Dawn's DEPS (third_party/vulkan-loader/src): the loader of its Vulkan headers (1.4.368), the Linux
            # prefix's
            "loader": ("KhronosGroup/Vulkan-Loader", one("VK_LOADER_COMMIT"), one("VK_LOADER_SHA256"))}  # fmt: skip


def run(*argv, cwd=None, env=None) -> None:
    print("+", " ".join(map(str, argv)), flush=True)
    subprocess.run([str(a) for a in argv], cwd=cwd, env=env, check=True)


def archive(repo: str, commit: str, sha256: str, dest: Path) -> None:
    """GitHub's archive of a commit, its SHA-256 checked, unpacked into DEST without its top directory."""
    req = urllib.request.Request(f"https://github.com/{repo}/archive/{commit}.tar.gz",
                                 headers={"User-Agent": "lds-build"})  # fmt: skip
    with tempfile.TemporaryFile() as f:
        with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 (an https URL of this file)
            shutil.copyfileobj(r, f)
        f.seek(0)
        got = hashlib.file_digest(f, "sha256").hexdigest()
        if got != sha256:
            raise SystemExit(f"{repo} {commit}: sha256 {got}, expected {sha256}")
        f.seek(0)
        with tarfile.open(fileobj=f, mode="r:gz") as tar:
            members = []
            for m in tar.getmembers():
                rest = m.name.partition("/")[2]
                if not rest:
                    continue
                m.name = rest
                if m.islnk():
                    m.linkname = m.linkname.partition("/")[2]
                members.append(m)
            dest.mkdir(parents=True, exist_ok=True)
            tar.extractall(dest, members, filter="data")


def apply(src: Path, text: str) -> None:
    """A patch (text) applied to SRC as patch -p1 --fuzz=0 (git apply: every hunk exact, or nothing)."""
    if not text:
        return
    patch = src.parent / "lds.patch"
    patch.write_bytes(text.encode("utf-8"))
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(src.parent)}  # never a repository above SRC
    run("git", "-c", "core.autocrlf=false", "apply", "-p1", "--whitespace=nowarn", patch, cwd=src, env=env)
    patch.unlink()


def series(directory: str, patches: list[Path]) -> str:
    return "".join(subtree(directory, p.read_text(encoding="utf-8")) for p in patches)


def stamp(*parts) -> str:
    # the hunks Dawn and SwiftShader take from the LDS Chromium series, not the whole series (0095's noise rebuilt both)
    h = hashlib.sha256(json.dumps(parts).encode())
    h.update(series("third_party/dawn", sorted(CHROMIUM.glob("*-lds-swiftshader-*.patch"))).encode())
    h.update(series("third_party/swiftshader", sorted(CHROMIUM.glob("*.patch"))).encode())
    for p in [*sorted(WEBKIT.glob("dawn/*.patch")), *sorted(WEBKIT.glob("swiftshader/*.patch")), Path(__file__)]:
        h.update(p.read_bytes())
    return h.hexdigest()


def fresh(path: Path, mark: str) -> bool:
    done = path / ".done"
    return done.exists() and done.read_text().strip() == mark


def dawn(deps: Path, p: dict, jobs: int) -> None:
    root = deps / "dawn"
    mark = stamp(p["dawn"], p["dawn_deps"], JINJA)
    if fresh(root, mark):
        return
    shutil.rmtree(root, ignore_errors=True)
    src = root / "src"
    archive(*p["dawn"], src)
    for directory, repo, commit, sha in p["dawn_deps"]:
        archive(repo, commit, sha, src / directory)
    # build.sh: the series' Dawn change for SwiftShader (0055), then native/webkit/dawn's
    apply(src, series("third_party/dawn", sorted(CHROMIUM.glob("*-lds-swiftshader-*.patch"))))
    for patch in sorted(WEBKIT.glob("dawn/*.patch")):
        apply(src, patch.read_text(encoding="utf-8"))
    py = root / "py"
    run(sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--target", py, *JINJA)
    run("cmake", "-G", "Ninja", "-S", src, "-B", root / "build", *CL, f"-DCMAKE_INSTALL_PREFIX={root / 'sdk'}",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreadedDLL",  # WebKit's CRT (/MD)
        "-DDAWN_ENABLE_INSTALL=ON", "-DDAWN_BUILD_MONOLITHIC_LIBRARY=STATIC", "-DBUILD_SHARED_LIBS=OFF",
        "-DDAWN_BUILD_SAMPLES=OFF", "-DDAWN_BUILD_TESTS=OFF", "-DDAWN_BUILD_PROTOBUF=OFF", "-DTINT_BUILD_TESTS=OFF",
        "-DTINT_BUILD_CMD_TOOLS=OFF", "-DTINT_BUILD_IR_BINARY=OFF", "-DDAWN_USE_GLFW=OFF",
        "-DDAWN_ENABLE_DESKTOP_GL=OFF", "-DDAWN_ENABLE_OPENGLES=OFF", "-DDAWN_ENABLE_NULL=ON",
        "-DDAWN_ENABLE_VULKAN=ON", "-DDAWN_ENABLE_D3D11=OFF", "-DDAWN_ENABLE_D3D12=OFF", "-DDAWN_USE_WINDOWS_UI=OFF",
        "-DTINT_BUILD_GLSL_WRITER=OFF", "-DTINT_BUILD_GLSL_VALIDATOR=OFF", "-DTINT_BUILD_HLSL_WRITER=OFF",
        "-DTINT_BUILD_MSL_WRITER=OFF", "-DTINT_BUILD_SPV_READER=OFF", "-DDAWN_ENABLE_SPIRV_VALIDATION=OFF",
        f"-DDAWN_JINJA2_DIR={py / 'jinja2'}", f"-DDAWN_MARKUPSAFE_DIR={py / 'markupsafe'}")  # fmt: skip
    run("ninja", "-C", root / "build", "-j", jobs)
    run("cmake", "--install", root / "build")
    (root / ".done").write_text(mark)


def swiftshader(deps: Path, p: dict, jobs: int) -> Path:
    root = deps / "swiftshader"
    mark = stamp(p["swiftshader"])
    if not fresh(root, mark):
        shutil.rmtree(root, ignore_errors=True)
        src = root / "src"
        archive(*p["swiftshader"], src)
        # build.sh: every change of the series to third_party/swiftshader, then native/webkit/swiftshader's
        apply(src, series("third_party/swiftshader", sorted(CHROMIUM.glob("*.patch"))))
        for patch in sorted(WEBKIT.glob("swiftshader/*.patch")):
            apply(src, patch.read_text(encoding="utf-8"))
        run("cmake", "-G", "Ninja", "-S", src, "-B", root / "build", *CL, "-DSWIFTSHADER_BUILD_VULKAN=ON",
            "-DSWIFTSHADER_BUILD_PVR=OFF", "-DSWIFTSHADER_BUILD_TESTS=OFF", "-DSWIFTSHADER_BUILD_BENCHMARKS=OFF",
            "-DSWIFTSHADER_WARNINGS_AS_ERRORS=OFF", "-DREACTOR_BACKEND=Subzero", "-DSWIFTSHADER_ENABLE_ASTC=ON",
            "-DCMAKE_CXX_FLAGS=-DSWIFTSHADER_LEGACY_PRECISION=true -DSWIFTSHADER_ZERO_INITIALIZE_DEVICE_MEMORY "
            "-DSWIFTSHADER_HIGH_PRECISION_FILTERING")  # fmt: skip
        run("ninja", "-C", root / "build", "-j", jobs, "vk_swiftshader")
        (root / ".done").write_text(mark)
    return min((root / "build").rglob("vk_swiftshader.dll"), key=lambda d: len(d.parts))


def loader(deps: Path, p: dict, jobs: int) -> Path:
    root = deps / "vulkan-loader"
    headers = deps / "dawn" / "src" / "third_party" / "vulkan-headers" / "src"  # Dawn's (1.4.368)
    mark = stamp(p["loader"], [d for d in p["dawn_deps"] if "vulkan-headers" in d[0]])
    if not fresh(root, mark):
        shutil.rmtree(root, ignore_errors=True)
        archive(*p["loader"], root / "src")
        run("cmake", "-G", "Ninja", "-S", headers, "-B", root / "headers-build", *CL,
            f"-DCMAKE_INSTALL_PREFIX={root / 'headers'}")  # fmt: skip
        run("cmake", "--install", root / "headers-build")
        run("cmake", "-G", "Ninja", "-S", root / "src", "-B", root / "build", *CL,
            f"-DCMAKE_PREFIX_PATH={root / 'headers'}", "-DLOADER_USE_UNSAFE_FILE_SEARCH=ON", "-DBUILD_TESTS=OFF",
            "-DUPDATE_DEPS=OFF", "-DBUILD_WERROR=OFF")  # fmt: skip
        run("ninja", "-C", root / "build", "-j", jobs)
        (root / ".done").write_text(mark)
    return next((root / "build").rglob("vulkan-1.dll"))


def stage(deps: Path, p: dict, swiftshader_dll: Path, loader_dll: Path) -> Path:
    """DEPS\\webgpu-root: what the prefix carries for WebGPU, laid out as the prefix (manifest.py copies it)."""
    out = deps / "webgpu-root"
    shutil.rmtree(out, ignore_errors=True)
    (out / "lib" / "swiftshader").mkdir(parents=True)
    (out / "bin").mkdir()
    shutil.copy2(swiftshader_dll, out / "lib" / "swiftshader" / "vk_swiftshader.dll")
    # the loader takes library_path relative to the manifest (build.sh's swiftshader_install)
    icd = {"file_format_version": "1.0.0", "ICD": {"library_path": ".\\vk_swiftshader.dll", "api_version": "1.0.5"}}
    (out / "lib" / "swiftshader" / "vk_swiftshader_icd.json").write_text(json.dumps(icd) + "\n")
    shutil.copy2(loader_dll, out / "bin" / "vulkan-1.dll")
    for name, licence in (("dawn", deps / "dawn" / "src" / "LICENSE"),
                          ("swiftshader", deps / "swiftshader" / "src" / "LICENSE.txt"),
                          ("vulkan-loader", deps / "vulkan-loader" / "src" / "LICENSE.txt")):  # fmt: skip
        (out / "share" / name).mkdir(parents=True)
        shutil.copy2(licence, out / "share" / name / "LICENSE")
    info = {"dawn": p["dawn"][1], "swiftshader": p["swiftshader"][1], "vulkan_loader": p["loader"][1]}
    (out / "webgpu.json").write_text(json.dumps(info, indent=2) + "\n")
    return out


def angle_vulkan(deps: Path, p: dict) -> Path:
    """DEPS\\angle-vulkan: what WebKit's ANGLE lacks of its Vulkan backend (patch 0071; win/0004's
    LDS_ANGLE_VULKAN_DIR), build.sh's pins: the Vulkan and SPIR-V headers (GitHub archives), VulkanMemoryAllocator's
    header."""
    root = deps / "angle-vulkan"
    mark = stamp(p["angle_deps"], p["vma"])
    if fresh(root, mark):
        return root
    shutil.rmtree(root, ignore_errors=True)
    for directory, repo, commit, sha in p["angle_deps"]:
        archive(repo, commit, sha, root / directory)
    commit, sha = p["vma"]
    url = ("https://chromium.googlesource.com/external/github.com/GPUOpen-LibrariesAndSDKs/VulkanMemoryAllocator/+/"
           f"{commit}/include/vk_mem_alloc.h?format=TEXT")  # fmt: skip
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "lds-build"}), timeout=300) as r:  # noqa: S310
        header = base64.b64decode(r.read())
    if hashlib.sha256(header).hexdigest() != sha:
        raise SystemExit(f"vk_mem_alloc.h {commit}: sha256 {hashlib.sha256(header).hexdigest()}, expected {sha}")
    (root / "vma" / "include").mkdir(parents=True)
    (root / "vma" / "include" / "vk_mem_alloc.h").write_bytes(header)
    (root / ".done").write_text(mark)
    return root


def main(deps: Path, jobs: int) -> None:
    p = pins()
    angle_vulkan(deps, p)
    dawn(deps, p, jobs)
    out = stage(deps, p, swiftshader(deps, p, jobs), loader(deps, p, jobs))
    print(f"Dawn {p['dawn'][1][:12]} in {deps / 'dawn' / 'sdk'}; SwiftShader {p['swiftshader'][1][:12]} and the "
          f"Vulkan loader {p['loader'][1][:12]} staged in {out}")  # fmt: skip


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\wk\deps"), int(sys.argv[2]) if len(sys.argv) > 2 else 16)
