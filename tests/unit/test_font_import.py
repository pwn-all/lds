"""The user's own font files (LDS ships no Apple or Microsoft font, the user may import theirs at
their own risk): `lds fonts import` reads files, directories and zip/tar archives safely, each library file gets the
OS it comes from, and a session never loads another OS's file (a Windows identity Windows' Arial, a Mac one the
Mac's). Test fonts are an open font (DejaVu) with its name table rewritten: no Apple or Microsoft file is used."""

import io
import struct
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from lds.devicelab import fonts
from lds.devicelab.fonts import FontLibrary, foreign_files, identity_platform, path_platform, platforms
from lds.devicelab.resolve import HostInfo
from lds.runtime.browser import emulation

BASE = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
needs_base = pytest.mark.skipif(not BASE.is_file(), reason="needs DejaVu Sans")
needs_fc = pytest.mark.skipif(not fonts.fontconfig.available("fc-query"), reason="needs fontconfig")
WINDOWS_NOTE = {13: "Microsoft supplied font. You may use this font to create, display, and print content."}
MAC_NOTE = {0: "© 2006 The Monotype Corporation. All Rights Reserved."}  # a Mac's Arial says no Apple


def font(family: str, notes: dict[int, str] | None = None, extra: dict[bytes, bytes] | None = None) -> bytes:
    """DejaVu Sans renamed `family`, with more name strings and tables (checksums left 0: FreeType does not check)."""
    src = BASE.read_bytes()
    n = struct.unpack(">H", src[4:6])[0]
    tables = {}
    for i in range(n):
        tag, _sum, off, size = struct.unpack(">4sIII", src[12 + 16 * i : 28 + 16 * i])
        tables[tag] = src[off : off + size]
    ps = family.replace(" ", "") + "-Regular"
    recs = {1: family, 2: "Regular", 4: f"{family} Regular", 6: ps, **(notes or {})}
    rows, strings = [], b""
    for nid, text in sorted(recs.items()):
        raw = text.encode("utf-16-be")
        rows.append(struct.pack(">6H", 3, 1, 0x409, nid, len(raw), len(strings)))
        strings += raw
    tables[b"name"] = struct.pack(">3H", 0, len(rows), 6 + 12 * len(rows)) + b"".join(rows) + strings
    tables.update(extra or {})
    off, head, body = 12 + 16 * len(tables), b"", b""
    for tag in sorted(tables):
        data = tables[tag]
        head += struct.pack(">4sIII", tag, 0, off + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    return src[:4] + struct.pack(">4H", len(tables), 0, 0, 0) + head + body


def zipped(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def tarred(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("evil-link.ttf")  # a link member is never followed
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    return buf.getvalue()


def test_the_platform_names_and_paths():
    assert [identity_platform(o) for o in ("macos", "ios", "windows", "android", "linux", "chromeos", None, "x")] == [
        "macos", "macos", "windows", "android", "linux", "linux", None, None]  # fmt: skip
    assert path_platform("Users/me/raw/System/Library/Fonts/Supplemental/Arial.ttf") == "macos"
    assert path_platform("Library/Fonts/Arial Unicode.ttf") == "macos"
    assert path_platform(r"C:\Windows\Fonts\arial.ttf") == "windows"
    assert path_platform("Users/me/AppData/Local/Microsoft/Windows/Fonts/x.ttf") == "windows"
    assert path_platform("pixel/system/fonts/Roboto-Regular.ttf") == "android"
    assert path_platform("arial.ttf") is None and path_platform("usr/share/fonts/x.ttf") is None
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15"
    assert [fonts.env_platform(e) for e in ({"user_agent": ua}, {"platform": "Win32"}, {})] == [
        "macos", "windows", fonts.HOST_PLATFORM]  # fmt: skip


@needs_base
def test_what_a_file_itself_says(tmp_path):
    """Windows' own files carry "Microsoft supplied font"; a Mac's AAT tables or an Apple copyright mark it; an open
    font and a Mac's Monotype Arial say neither."""
    cases = {"win.ttf": font("Arial", WINDOWS_NOTE), "mac.ttf": font("Arial", MAC_NOTE),
             "aat.ttf": font("Geneva", extra={b"morx": b"\0" * 8}), "apple.ttf": font("X", {0: "© 2015 Apple Inc."}),
             "open.ttf": BASE.read_bytes(), "junk.ttf": b"\0\1\0\0"}  # fmt: skip
    found = {}
    for name, data in cases.items():
        (tmp_path / name).write_bytes(data)
        found[name] = fonts.intrinsic_platform(tmp_path / name)
    assert found == {"win.ttf": "windows", "mac.ttf": None, "aat.ttf": "macos", "apple.ttf": "macos",
                     "open.ttf": None, "junk.ttf": None}  # fmt: skip


@needs_base
@needs_fc
async def test_an_import_reads_archives_safely_and_each_identity_loads_its_own_oss_file(tmp_path, monkeypatch):
    lib = FontLibrary(tmp_path / "data")
    monkeypatch.setattr(fonts, "MAX_IMPORT_FONT", 2 << 20)  # a zip bomb's member: cut off here, never written whole
    mac_zip = tmp_path / "up" / "mac.zip"
    mac_zip.parent.mkdir()
    mac_zip.write_bytes(zipped({
        "raw/System/Library/Fonts/Supplemental/Arial.ttf": font("Arial", MAC_NOTE),  # the path says Mac
        "raw/Geneva.ttf": font("Geneva", extra={b"morx": b"\0" * 8}),  # its AAT table says Mac
        "../../../../outside/evil.ttf": font("Evil Sans"),  # a name only: never a path outside the import
        "raw/notes.txt": b"not a font",
        "raw/bomb.ttf": b"\0\1\0\0" + b"\0" * (4 << 20),
        "raw/broken.ttf": b"\0\1\0\0 not a font",
    }))  # fmt: skip
    win_tar = tmp_path / "up" / "windows.tar.gz"
    win_tar.write_bytes(tarred({"fonts/arial.ttf": font("Arial", WINDOWS_NOTE),
                                "fonts/SansSerifCollection.ttf": font("Sans Serif Collection")}))  # fmt: skip
    dry = await fonts.import_fonts(lib, [("mac.zip", mac_zip)], dry_run=True)
    assert dry["dry_run"] and len(dry["added"]) == 3 and not list(lib.dir.glob("*.ttf"))
    mac = await fonts.import_fonts(lib, [("mac.zip", mac_zip)])
    assert sorted(mac["added"]) == ["Arial.ttf", "Geneva.ttf", "evil.ttf"] and mac["skipped"] == 1
    assert set(mac["refused"]) == {"raw/bomb.ttf", "raw/broken.ttf"} and "MiB" in mac["refused"]["raw/bomb.ttf"]
    assert not (tmp_path / "outside").exists() and not (tmp_path.parent / "outside").exists()
    win = await fonts.import_fonts(lib, [("windows.tar.gz", win_tar)])
    assert sorted(win["added"]) == ["SansSerifCollection.ttf", "arial.ttf"] and win["platforms"] == {"windows": 2}
    tags = platforms(lib.dir)
    # the path; the AAT table; the rest of one Mac's import; Windows' own string; the rest of one PC's import
    assert tags == {"Arial.ttf": ("macos", "path"), "Geneva.ttf": ("macos", "metadata"), "evil.ttf": ("macos", "batch"),
                    "arial.ttf": ("windows", "metadata"), "SansSerifCollection.ttf": ("windows", "batch")}  # fmt: skip
    listed = {f["name"]: f["platform"] for f in await lib.list()}
    assert listed["Arial.ttf"] == "macos" and listed["arial.ttf"] == "windows"
    # the session's fontconfig: an identity of one OS never loads the other's Arial
    for plat, want in (("windows", "arial.ttf"), ("macos", "Arial.ttf"), ("android", None), ("linux", None)):
        conf = tmp_path / f"{plat}.conf"
        conf.write_text(emulation.fontconfig_conf(["Arial"], lib.dir, cache=tmp_path / f"cache-{plat}",
                                                  library_only=True, reject=foreign_files(lib.dir, plat)))  # fmt: skip
        env = {"FONTCONFIG_FILE": str(conf), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
        out = subprocess.run(["fc-list", "-f", "%{file}\n"], env=env, capture_output=True, text=True).stdout
        assert sorted(Path(f).name for f in out.split()) == ([want] if want else []), (plat, out)
    # the same files again: nothing added; an explicit platform retags what the library has
    again = await fonts.import_fonts(lib, [("mac.zip", mac_zip)], platform="linux")
    assert (again["added"], again["present"]) == ([], 3) and platforms(lib.dir)["Arial.ttf"] == ("linux", "explicit")
    lib.delete("Arial.ttf")
    assert "Arial.ttf" not in fonts._read_json(lib.dir / fonts.PLATFORM_FILE)
    # a file replaced by hand is no longer the recorded one: what it says itself counts
    (lib.dir / "evil.ttf").write_bytes(font("Evil Sans", WINDOWS_NOTE))
    assert platforms(lib.dir)["evil.ttf"] == ("windows", "metadata")


@needs_base
async def test_a_file_of_no_os_gives_way_to_the_identitys_own_file_of_its_family(tmp_path):
    """The open fonts' AOSP NotoSansAdlam-VF.ttf (no OS) beside a Mac's own Noto Sans Adlam drew a Mac
    identity's Latin at 700, which a Mac draws in Times Bold: an identity never sees an open font LDS fetched whose
    family its OS's files have; other identities still do. A user's file of no OS (a Mac's Hiragino whose import
    record did not survive a copy) and a fetched one of another family stay everyone's."""
    lib = FontLibrary(tmp_path / "data")
    mac = tmp_path / "mac.zip"
    mac.write_bytes(zipped({"raw/System/Library/Fonts/Supplemental/NotoSansAdlam-Regular.ttf": font("Noto Sans Adlam")}))
    await fonts.import_fonts(lib, [("mac.zip", mac)])
    record = {}
    for name, family in (("NotoSansAdlam-VF.ttf", "Noto Sans Adlam"), ("Other.ttf", "Other Sans")):
        (lib.dir / name).write_bytes(font(family))
        st = (lib.dir / name).stat()
        record[name] = {"origin": "fetched", "sha256": "0" * 64, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    fonts._write_origins(lib.dir, {**fonts._read_origins(lib.dir), **record})
    (lib.dir / "UserCopy.ttf").write_bytes(font("Noto Sans Adlam"))  # the user's, no record
    assert platforms(lib.dir)["NotoSansAdlam-VF.ttf"] == (None, None)
    assert foreign_files(lib.dir, "macos") == [lib.dir / "NotoSansAdlam-VF.ttf"]
    assert foreign_files(lib.dir, "android") == [lib.dir / "NotoSansAdlam-Regular.ttf"]
    assert foreign_files(lib.dir, "windows") == [lib.dir / "NotoSansAdlam-Regular.ttf"]


def test_a_host_seen_as_an_identity_of_one_os():
    host = HostInfo("linux", None, False, {"Arial"}, library_families={"Arial"},
                    platform_fonts={"macos": {"library_families": {"Helvetica"}}})  # fmt: skip
    assert host.for_platform("ios").library_families == {"Helvetica"}  # an iPhone takes the Mac's files
    assert host.for_platform("windows") is host and host.for_platform(None) is host


def test_reject_rules_name_files_as_fontconfig_spells_them():
    rules = emulation.reject_files([Path("/data/fonts/Arial (1).ttf")])
    assert rules == "  <selectfont><rejectfont><glob>/data/fonts/Arial (1).ttf</glob></rejectfont></selectfont>\n"
    # fontconfig has no escape for its wildcards: each takes one character, its own too
    assert "<glob>/data/fonts/x?y?&amp;.ttf</glob>" in emulation.reject_files([Path("/data/fonts/x*y?&.ttf")])
    assert emulation.reject_files([]) == ""
    from pathlib import PureWindowsPath

    # Windows: an absolute glob becomes C:/d/fonts/x.ttf, the build's fontconfig names the file C:\d\fonts\x.ttf and
    # GStreamer's (WebKit) C:/d/fonts\x.ttf; a relative glob stays as written and "?" takes either separator
    assert "<glob>*?lds?fonts?arial.ttf</glob>" in emulation.reject_files([PureWindowsPath(r"C:\lds\fonts\arial.ttf")])


@needs_base
@needs_fc
def test_fc_list_leaves_out_exactly_the_rejected_files(tmp_path):
    """fc-list, started outside the library, lists every file but the rejected ones: not another file whose name differs
    in case, nor one a wildcard in the rejected name would also cover."""
    lib = tmp_path / "lib"
    lib.mkdir()
    for name in ("Arial.ttf", "arial.ttf", "x*y.ttf", "xzzy.ttf"):
        (lib / name).write_bytes(font("Arial"))
    conf = tmp_path / "fonts.conf"
    conf.write_text(emulation.fontconfig_conf(None, lib, cache=tmp_path / "cache", library_only=True,
                                              reject=[lib / "Arial.ttf", lib / "x*y.ttf"]))  # fmt: skip
    env = {"FONTCONFIG_FILE": str(conf), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    out = subprocess.run(["fc-list", "-f", "%{file}\n"], env=env, cwd=tmp_path, capture_output=True, text=True).stdout
    assert sorted(Path(f).name for f in out.split()) == ["arial.ttf", "xzzy.ttf"]


def test_a_decomposed_library_name_is_a_font_file_name(tmp_path):
    """Files an older import stored under a Mac's decomposed name (ヒラギノ, U+3099) stay reachable: tagging them failed
    the whole `lds fonts import` with bad_name (lab); a separator is still refused."""
    lib = FontLibrary(tmp_path)
    nfd = "ヒラギノ W4.ttc"
    (lib.dir / nfd).write_bytes(b"x")
    assert lib.path(nfd).name == nfd
    lib.set_platform(nfd, "macos", "explicit")
    for bad in ("../x.ttf", "a/b.ttf", ".hidden.ttf"):
        with pytest.raises(fonts.LdsError):
            lib.path(bad)


def without(data: bytes, drop: set[bytes]) -> bytes:
    """An sfnt without the tables `drop`, every other table's bytes kept."""
    n = struct.unpack(">H", data[4:6])[0]
    tables = {}
    for i in range(n):
        tag, _sum, off, size = struct.unpack(">4sIII", data[12 + 16 * i : 28 + 16 * i])
        if tag not in drop:
            tables[tag] = data[off : off + size]
    off, head, body = 12 + 16 * len(tables), b"", b""
    for tag in sorted(tables):
        body += b"\0" * (-(off + len(body)) % 8)
        head += struct.pack(">4sIII", tag, 0, off + len(body), len(tables[tag]))
        body += tables[tag]
    return data[:4] + struct.pack(">4H", len(tables), 0, 0, 0) + head + body


def sfnt_tables(data: bytes, face: int = 0) -> dict[bytes, tuple[int, int]]:
    at = struct.unpack(">I", data[12 + 4 * face : 16 + 4 * face])[0] if data[:4] == b"ttcf" else 0
    n = struct.unpack(">H", data[at + 4 : at + 6])[0]
    return {r[0]: (r[2], r[3]) for r in (struct.unpack(">4sIII", data[at + 12 + 16 * i : at + 28 + 16 * i])
                                         for i in range(n))}  # fmt: skip


@needs_base
@needs_fc
async def test_an_hvgl_font_without_other_outlines_becomes_readable_and_stays_the_users_file(tmp_path, monkeypatch):
    # PingFang since macOS 26: hvgl outlines only, no loca, which FreeType and so fontconfig refuse
    hvgl = struct.pack("<HHIIIII", 3, 1, 0, 0, 24, 0, 0) + struct.pack("<I", 0) + b"\x55" * 4
    plain = without(font("HV Sans", extra={b"hvgl": hvgl}), {b"glyf", b"loca"})
    # a collection of two faces sharing their tables, as PingFangUI.ttc's 32 faces share one hvgl
    body = plain[12 + 16 * struct.unpack(">H", plain[4:6])[0]:]
    dir_len = 12 + 16 * struct.unpack(">H", plain[4:6])[0]
    start = 12 + 8
    shift = start + 2 * dir_len
    shift += -shift % 8
    dirs = b""
    for _ in range(2):
        n = struct.unpack(">H", plain[4:6])[0]
        dirs += plain[:12] + b"".join(
            struct.pack(">4sIII", *(lambda r: (r[0], r[1], r[2] - dir_len + shift, r[3]))(
                struct.unpack(">4sIII", plain[12 + 16 * i : 28 + 16 * i]))) for i in range(n))
    ttc = struct.pack(">4sII2I", b"ttcf", 0x00010000, 2, start, start + dir_len) + dirs
    ttc += b"\0" * (shift - len(ttc)) + body
    assert fonts.hvgl_readable(font("Plain Sans")) is None  # TrueType outlines: nothing to do
    out = fonts.hvgl_readable(ttc)
    for face in (0, 1):
        old, new = sfnt_tables(ttc, face), sfnt_tables(out, face)
        assert set(new) == set(old) | {b"glyf", b"loca"}
        for tag, (off, size) in old.items():
            if tag != b"head":
                assert out[new[tag][0] : new[tag][0] + size] == ttc[off : off + size], tag
        assert new[b"hvgl"][0] % 8 == old[b"hvgl"][0] % 8  # the engines read hvgl's Float64 values in place
        head = out[new[b"head"][0] : new[b"head"][0] + 54]
        assert head[50:52] == b"\0\0" and new[b"loca"][1] == 2 * (struct.unpack(">H", out[new[b"maxp"][0] + 4:
                                                                                   new[b"maxp"][0] + 6])[0] + 1)
    monkeypatch.setattr(fonts, "HOST_PLATFORM", "linux")
    lib = FontLibrary(tmp_path / "data")
    up = tmp_path / "PingFangUI.ttc"
    up.write_bytes(ttc)
    dry = await fonts.import_fonts(lib, [("PingFangUI.ttc", up)], platform="macos", dry_run=True)
    assert (dry["added"], dry["refused"]) == (["PingFangUI.ttc"], {}) and not await lib.list()  # as the import: read
    first = await fonts.import_fonts(lib, [("System/Library/PrivateFrameworks/FontServices.framework/Resources/"
                                            "Reserved/PingFangUI.ttc", up)])  # fmt: skip
    assert first["added"] == ["PingFangUI.ttc"] and first["files"]["PingFangUI.ttc"]["platform"] == "macos"
    assert {f["family"] for f in (await lib.list())[0]["faces"]} == {"HV Sans"}
    again = await fonts.import_fonts(lib, [("PingFangUI.ttc", up)])  # the user's file of that SHA-256 is there
    assert (again["added"], again["present"]) == ([], 1)
    lib.delete("PingFangUI.ttc")
    assert not fonts._read_json(lib.dir / fonts.REWRITTEN_FILE)
    monkeypatch.setattr(fonts, "HOST_PLATFORM", "macos")  # a Mac reads PingFang through CoreText: no rewrite
    assert fonts.make_readable(up) is None and up.read_bytes() == ttc
