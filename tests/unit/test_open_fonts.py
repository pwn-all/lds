"""The open fonts LDS downloads into the font library (lds.devicelab.open_fonts): the manifest covers Android's
fonts.xml from official sources only, every file is pinned and checked, the library gets each once with its
licence."""

import base64
import hashlib
import io
import json
import re
import tarfile
from typing import Any

import httpx
import pytest

from lds.core.errors import LdsError
from lds.devicelab import fonts, open_fonts
from lds.devicelab.fonts import FontLibrary
from lds.runtime.browser import android_fonts

HEX = re.compile(r"^[0-9a-f]{64}$")


def test_the_manifest_pins_every_fonts_xml_file_from_an_official_source():
    doc = open_fonts.manifest()
    entries = doc["fonts"]
    names = [f["name"] for f in entries]
    assert len(names) == len(set(names))
    android = {f["name"] for f in open_fonts.selected(["android"])}
    every = {f.file for r in android_fonts.RELEASES for fam in android_fonts.parse(r)[0] for f in fam.fonts}
    assert every - android == set(doc["not_available"]) and len(doc["not_available"]) <= 3, every - android
    for f in entries:
        assert fonts._NAME.fullmatch(f["name"]) and f["name"].lower().endswith(tuple(fonts.FONT_EXTS)), f["name"]
        limit = fonts.MAX_IMPORT_FONT if f["name"] == fonts.ANDROID_EMOJI_3D else fonts.MAX_FONT
        assert HEX.match(f["sha256"]) and 0 < f["size"] <= limit, f["name"]
        assert set(f["sets"]) <= set(open_fonts.SETS) and f["license"] in doc["licenses"], f["name"]
        assert httpx.URL(f["url"]).host in open_fonts.HOSTS and f["url"].startswith("https://"), f["url"]
        assert ("member" in f) == ("archive_sha256" in f) and ("member" not in f or HEX.match(f["archive_sha256"]))
        # open fonts only: no Apple or Microsoft family
        assert not re.match(r"(Arial|Times|Courier|Segoe|Calibri|Consolas|Helvetica|Menlo|SF|Apple|PingFang)",
                            f["name"]), f["name"]  # fmt: skip
    for lic in doc["licenses"].values():
        assert HEX.match(lic["sha256"]) and httpx.URL(lic["url"]).host in open_fonts.HOSTS
    for name in ("cjk", "emoji", "desktop"):
        assert open_fonts.selected([name])
    assert {"NotoSansCJK-Regular.ttc", "NotoColorEmoji.ttf"} <= {f["name"] for f in open_fonts.selected(["cjk",
                                                                                                         "emoji"])}
    with pytest.raises(LdsError, match="no open font set"):
        open_fonts.selected(["apple"])


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_fetched_3d_emoji_is_private_to_the_android_fallback(tmp_path, monkeypatch):
    name = fonts.ANDROID_EMOJI_3D
    [pin] = open_fonts.selected(["emoji-3d"])  # its own set: no other set and no default fetch brings 218 MiB
    assert "emoji-3d" not in open_fonts.DEFAULT_SETS and pin["sets"] == ["emoji-3d"]
    assert pin["name"] == name and pin["url"].endswith("/3D/fonts/" + name)
    assert open_fonts.emoji_3d_sha256() == pin["sha256"]
    # Noto 3D's sbix bitmap table used to classify it as a Mac font.
    monkeypatch.setattr(fonts, "_sfnt_marks", lambda _: ({b"sbix"}, b"GOOG", ""))
    lib = FontLibrary(tmp_path)
    path = lib.dir / name
    path.write_bytes(b"font")
    assert fonts.intrinsic_platform(path) is None
    monkeypatch.setitem(pin, "size", 5)
    copy = lib.dir / "Noto-3D-192 (1).ttf"
    copy.write_bytes(b"font2")  # a copy beside another file of that name
    for origin in (None, "imported", "fetched"):  # whatever put it there, and without a record of it
        if origin:
            lib.mark(name, origin)
        for platform in fonts.PLATFORMS:
            assert fonts.foreign_files(lib.dir, platform) == [copy, path], (origin, platform)
    copy.unlink()
    with pytest.raises(LdsError, match="missing or changed"):
        open_fonts.emoji_3d_path(lib.dir)
    monkeypatch.setitem(pin, "sha256", sha(b"font"))
    assert open_fonts.emoji_3d_path(lib.dir) == path


def test_a_download_is_taken_only_with_its_pinned_sha256():
    font = b"\x00\x01\x00\x00 font"
    entry = {"name": "A.ttf", "url": "https://android.googlesource.com/a", "encoding": "base64", "sha256": sha(font)}
    assert open_fonts.checked(entry, base64.b64encode(font)) == font
    with pytest.raises(LdsError, match="not the pinned"):
        open_fonts.checked(entry, base64.b64encode(font + b"x"))
    archive = _tar({"top/B.ttf": font, "top/LICENSE": b"OFL"})
    member = {"name": "B.ttf", "url": "https://github.com/x.tar.gz", "archive_sha256": sha(archive),
              "member": "top/B.ttf", "sha256": sha(font)}  # fmt: skip
    assert open_fonts.checked(member, archive) == font
    with pytest.raises(LdsError, match=r"archive .* is not the pinned one"):
        open_fonts.checked({**member, "archive_sha256": "0" * 64}, archive)


async def test_fetch_adds_each_font_once_with_its_licence(tmp_path, monkeypatch):
    regular, bold, licence = b"\x00\x01\x00\x00 regular", b"\x00\x01\x00\x00 bold", b"OFL 1.1"
    archive = _tar({"top/Bold.ttf": bold, "top/LICENSE": licence})
    served = {
        "https://android.googlesource.com/r?format=TEXT": base64.b64encode(regular),
        "https://github.com/x.tar.gz": archive,
    }
    doc = {
        "aosp_tag": "t", "not_available": [],
        "licenses": {"x-LICENSE.txt": {"url": "https://github.com/x.tar.gz", "archive_sha256": sha(archive),
                                       "member": "top/LICENSE", "sha256": sha(licence)}},
        "fonts": [
            {"name": "Regular.ttf", "url": "https://android.googlesource.com/r?format=TEXT", "encoding": "base64",
             "sha256": sha(regular), "size": len(regular), "license": "x-LICENSE.txt", "sets": ["android"]},
            {"name": "Bold.ttf", "url": "https://github.com/x.tar.gz", "archive_sha256": sha(archive),
             "member": "top/Bold.ttf", "sha256": sha(bold), "size": len(bold), "license": "x-LICENSE.txt",
             "sets": ["desktop"]},
        ],
    }  # fmt: skip
    monkeypatch.setattr(open_fonts, "manifest", lambda: doc)
    calls: list[str] = []
    tampered: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})  # gitiles' rate limit: again
        body = served[str(request.url)]
        return httpx.Response(200, content=base64.b64encode(regular + b"x") if str(request.url) in tampered else body)

    async def faces(self: Any, path: Any) -> list[dict[str, str]]:
        return [{"family": "X", "style": "Regular", "postscript_name": "X"}]

    monkeypatch.setattr(FontLibrary, "faces", faces)
    lib = FontLibrary(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await open_fonts.fetch(lib, ["android", "desktop"], client=client)
        assert result == {"added": ["Bold.ttf", "Regular.ttf"], "present": 0, "kept": [], "licenses": 1}
        assert (tmp_path / "fonts" / "Regular.ttf").read_bytes() == regular
        assert (tmp_path / "fonts" / "licenses" / "x-LICENSE.txt").read_bytes() == licence
        assert calls.count("https://github.com/x.tar.gz") == 1  # the archive once for its font and licence
        calls.clear()
        again = await open_fonts.fetch(lib, ["android", "desktop"], client=client)
        assert again == {"added": [], "present": 2, "kept": [], "licenses": 1} and calls == []  # nothing again
        lib.delete("Regular.ttf")
        tampered.add("https://android.googlesource.com/r?format=TEXT")
        calls.append("no 429 now")
        with pytest.raises(LdsError, match="not the pinned"):
            await open_fonts.fetch(lib, ["android"], client=client)
        assert not (tmp_path / "fonts" / "Regular.ttf").exists()
    monkeypatch.setitem(doc["fonts"][0], "url", "https://example.com/r")
    with pytest.raises(LdsError, match="not an official font source"):
        await open_fonts.fetch(lib, ["android"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_a_replaced_pin_gives_its_file_name_to_the_new_one(tmp_path, monkeypatch):
    """Android's NotoColorEmoji.ttf is the COLRv1 build (a Pixel 9a's emoji metrics), not the CBDT one LDS pinned
    first: a library with the old file gets the new one under the name fonts.xml gives, not beside it as "(1)"."""
    old, new = b"\x00\x01\x00\x00 cbdt", b"\x00\x01\x00\x00 colrv1"
    entry = {"name": "E.ttf", "url": "https://raw.githubusercontent.com/e", "sha256": sha(new), "size": len(new),
             "license": "e.txt", "sets": ["android"], "replaces": [sha(old)]}  # fmt: skip
    doc = {"aosp_tag": "t", "not_available": [], "fonts": [entry],
           "licenses": {"e.txt": {"url": "https://raw.githubusercontent.com/l", "sha256": sha(b"OFL")}}}  # fmt: skip
    monkeypatch.setattr(open_fonts, "manifest", lambda: doc)

    async def faces(self: Any, path: Any) -> list[dict[str, str]]:
        return [{"family": "E", "style": "Regular", "postscript_name": "E"}]

    monkeypatch.setattr(FontLibrary, "faces", faces)
    lib = FontLibrary(tmp_path)
    await lib.add("E.ttf", old)
    await lib.add("Other.ttf", old)  # the same bytes under another name (an upload) stay
    served = {"https://raw.githubusercontent.com/e": new, "https://raw.githubusercontent.com/l": b"OFL"}
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=served[str(r.url)]))
    async with httpx.AsyncClient(transport=transport) as client:
        assert (await open_fonts.fetch(lib, ["android"], client=client))["added"] == ["E.ttf"]
    assert (tmp_path / "fonts" / "E.ttf").read_bytes() == new and (tmp_path / "fonts" / "Other.ttf").read_bytes() == old
    assert sorted(p.name for p in (tmp_path / "fonts").glob("*.ttf")) == ["E.ttf", "Other.ttf"]
    pinned = {f["name"]: f for f in json.loads(open_fonts.MANIFEST.read_text(encoding="utf-8"))["fonts"]}
    emoji = pinned["NotoColorEmoji.ttf"]
    assert emoji["url"].endswith("/Noto-COLRv1-noflags.ttf") and len(emoji["replaces"]) == 1
    assert pinned["NotoColorEmojiFlags.ttf"]["url"].endswith("/NotoColorEmoji-flagsonly.ttf")  # flags: CBDT


async def test_a_fetch_replaces_what_lds_put_there_and_keeps_a_users_file(tmp_path, monkeypatch):
    """The library records which files LDS put there itself. A library from
    before the record gets it from the files' identity: a copy of a pinned file, of an AOSP release's or of this
    host's own font file of that name is LDS's, the rest the user's. A fetch replaces LDS's file of a pinned name (here
    an old copy of the host's font, and the pinned bytes an earlier fetch stored beside it as "B (1).ttf", which it
    takes instead of downloading them again), never a user's file of that name (a device's own adb pull)."""
    a_new, b_new, u_new = (b"\x00\x01\x00\x00 " + n for n in (b"a 17", b"b 17", b"u 17"))
    a_old, b_old, user = b"\x00\x01\x00\x00 a ubuntu", b"\x00\x01\x00\x00 b ubuntu", b"\x00\x01\x00\x00 vendor"

    def entry(name: str, data: bytes) -> dict[str, Any]:
        return {"name": name, "url": f"https://raw.githubusercontent.com/{name}", "sha256": sha(data),
                "size": len(data), "license": "l.txt", "sets": ["android"]}  # fmt: skip

    doc = {"aosp_tag": "t", "not_available": [], "fonts": [entry("A.ttf", a_new), entry("B.ttf", b_new),
           entry("U.ttf", u_new)], "licenses": {"l.txt": {"url": "https://raw.githubusercontent.com/l",
           "sha256": sha(b"OFL")}}}  # fmt: skip
    monkeypatch.setattr(open_fonts, "manifest", lambda: doc)
    host = tmp_path / "host"
    host.mkdir()
    (host / "A.ttf").write_bytes(a_old)  # this host's own font: the library's A.ttf is a copy of it
    (host / "B.ttf").write_bytes(b_old)
    monkeypatch.setattr("lds.platform.fontconfig.SYSTEM_FONT_DIRS", (str(host),))

    async def faces(self: Any, path: Any) -> list[dict[str, str]]:
        return [{"family": "X", "style": "Regular", "postscript_name": "X"}]

    monkeypatch.setattr(FontLibrary, "faces", faces)
    lib = FontLibrary(tmp_path)
    for name, data in (("A.ttf", a_old), ("B.ttf", b_old), ("B (1).ttf", b_new), ("U.ttf", user), ("V.ttf", u_new)):
        (lib.dir / name).write_bytes(data)  # a library from before the record
    assert lib.origins() == {"A.ttf": "imported", "B.ttf": "imported", "B (1).ttf": "fetched", "V.ttf": "fetched"}
    calls: list[str] = []
    served = {"https://raw.githubusercontent.com/A.ttf": a_new, "https://raw.githubusercontent.com/l": b"OFL"}

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(str(r.url))
        return httpx.Response(200, content=served[str(r.url)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await open_fonts.fetch(lib, ["android"], client=client)
    assert result == {"added": ["A.ttf", "B.ttf"], "present": 0, "kept": ["U.ttf"], "licenses": 1}
    assert calls == ["https://raw.githubusercontent.com/A.ttf", "https://raw.githubusercontent.com/l"]  # B: its copy
    files = {p.name: p.read_bytes() for p in lib.dir.glob("*.ttf")}
    assert files == {"A.ttf": a_new, "B.ttf": b_new, "U.ttf": user, "V.ttf": u_new}  # "B (1)" gone, U.ttf kept
    assert lib.origins() == {"A.ttf": "fetched", "B.ttf": "fetched", "V.ttf": "fetched"}
    (lib.dir / "V.ttf").write_bytes(b"\x00\x01\x00\x00 a user's file since")  # replaced by the user: theirs
    assert "V.ttf" not in lib.origins()
    lib.delete("A.ttf")
    assert "A.ttf" not in json.loads((lib.dir / fonts.ORIGIN_FILE).read_text())["files"]


async def test_a_users_file_of_another_os_with_a_pinned_name_gets_the_pinned_file_beside_it(tmp_path, monkeypatch):
    """A Mac's fonts imported with --platform macos hold NotoSansNKo-Regular.ttf (and Yi, Javanese,
    Tifinagh, Mongolian), a Mac's own version under the name fonts.xml pins. That file is macOS' and never an Android
    identity's (fonts.foreign_files), so keeping it in place of the pinned one left Android sessions on Windows without
    five scripts (fonts.coverage MISMATCH). The pinned file goes beside it, once; a user's untagged file stays."""
    pinned, mac, adb = b"\x00\x01\x00\x00 aosp", b"\x00\x01\x00\x00 mac", b"\x00\x01\x00\x00 adb"
    doc = {"aosp_tag": "t", "not_available": [], "licenses": {"l.txt": {"url": "https://raw.githubusercontent.com/l",
           "sha256": sha(b"OFL")}}, "fonts": [{"name": n, "url": f"https://raw.githubusercontent.com/{n}",
           "sha256": sha(pinned + n.encode()), "size": 9, "license": "l.txt", "sets": ["android"]}
           for n in ("N.ttf", "U.ttf")]}  # fmt: skip
    monkeypatch.setattr(open_fonts, "manifest", lambda: doc)
    monkeypatch.setattr("lds.platform.fontconfig.SYSTEM_FONT_DIRS", ())

    async def faces(self: Any, path: Any) -> list[dict[str, str]]:
        return [{"family": "X", "style": "Regular", "postscript_name": "X"}]

    monkeypatch.setattr(FontLibrary, "faces", faces)
    lib = FontLibrary(tmp_path)
    (lib.dir / "N.ttf").write_bytes(mac)
    (lib.dir / "U.ttf").write_bytes(adb)
    lib.set_platform("N.ttf", "macos", "explicit")
    calls: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(str(r.url))
        return httpx.Response(200, content=b"OFL" if r.url.path == "/l" else pinned + r.url.path[1:].encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await open_fonts.fetch(lib, ["android"], client=client)
        assert result == {"added": ["N (1).ttf"], "present": 0, "kept": ["U.ttf"], "licenses": 1}
        again = await open_fonts.fetch(lib, ["android"], client=client)
    assert again == {"added": [], "present": 1, "kept": ["U.ttf"], "licenses": 1}  # once: no "N (2)"
    files = {p.name: p.read_bytes() for p in lib.dir.glob("*.ttf")}
    assert files == {"N.ttf": mac, "N (1).ttf": pinned + b"N.ttf", "U.ttf": adb}
    assert [c for c in calls if c.endswith(".ttf")] == ["https://raw.githubusercontent.com/N.ttf"]
    assert fonts.foreign_files(lib.dir, "android") == [lib.dir / "N.ttf"]


def test_the_scripts_set_brings_the_open_families_a_mac_draws_five_scripts_with():
    """Syriac, thaana, nko, javanese and tifinagh (and Armenian, Myanmar) without a Mac's files."""
    names = {f["name"] for f in open_fonts.selected(["scripts"])}
    for prefix in ("NotoSansArmenian-", "NotoSansMyanmar-", "NotoSansSyriac", "NotoSansThaana-", "NotoSansNKo-",
                   "NotoSansJavanese-", "NotoSansTifinagh-"):  # fmt: skip
        assert any(n.startswith(prefix) for n in names), prefix
    assert open_fonts.summary({})["sets"]["scripts"]["files"] == len(names)


@pytest.mark.skipif(not fonts.fontconfig.available("fc-query"), reason="needs fc-query")
async def test_import_system_copies_this_machines_fonts_once_and_checks_the_devices_hashes(tmp_path, monkeypatch):
    """`lds fonts import-system` takes the OS's own files (no upload limit), each once; with a snapshot's
    fonts.faces only the files whose SHA-256 the device had, and it names the faces this machine has no file for."""
    import shutil
    from pathlib import Path

    candidates = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")  # fmt: skip
    src = next((Path(p) for p in candidates if Path(p).is_file()), None)
    if src is None:
        pytest.skip("no DejaVu or Liberation file on this host")
    system = tmp_path / "system" / "Supplemental"
    system.mkdir(parents=True)
    shutil.copyfile(src, system / src.name)
    (system / "notes.txt").write_text("not a font")
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    lib = FontLibrary(tmp_path / "data")
    dirs = [str(tmp_path / "system")]
    dry = await fonts.import_system(lib, dry_run=True, dirs=dirs)
    assert dry["added"] == [src.name] and not any(lib.dir.glob("*.ttf"))
    faces = [{"sha256": "0" * 64, "family": "SF Pro", "postscript_name": "SFPro-Regular"}]
    none = await fonts.import_system(lib, faces, dirs=dirs)
    assert (none["added"], none["matched"], none["missing"]) == ([], 0, ["SFPro-Regular"])
    done = await fonts.import_system(lib, [*faces, {"sha256": sha, "family": "x"}], dirs=dirs)
    assert done["added"] == [src.name] and done["matched"] == 1 and (lib.dir / src.name).is_file()
    again = await fonts.import_system(lib, dirs=dirs)
    assert (again["added"], again["present"]) == ([], 1)
    # Chrome on macOS hashes a font rebuilt from CoreText's tables: the face is found by its PostScript name
    ps = (await lib.faces(src))[0]["postscript_name"]
    mac = await fonts.import_system(FontLibrary(tmp_path / "mac"), [{"sha256": "1" * 64, "postscript_name": ps}],
                                    dry_run=True, dirs=dirs)  # fmt: skip
    assert (mac["added"], mac["matched"], mac["missing"]) == ([src.name], 1, [])
    # the OS font system's own names and files outside the font directories (CoreText: a named instance's
    # Skia-Regular_Black, PingFang's FontServices Reserved/PingFangUI.ttc; Windows: a package's shared fonts)
    reserved = tmp_path / "Reserved" / "PingFangUI.ttc"
    reserved.parent.mkdir()
    reserved.write_bytes(src.read_bytes() + b"\0")
    monkeypatch.setattr(fonts.fontconfig, "SYSTEM_FONT_DIRS", tuple(dirs))
    monkeypatch.setattr(fonts.fontconfig, "os_font_files", lambda: {"PingFangSC-Regular": str(reserved)})
    osr = await fonts.import_system(FontLibrary(tmp_path / "os"), [{"sha256": "2" * 64,
                                    "postscript_name": "PingFangSC-Regular"}], dry_run=True)  # fmt: skip
    assert (osr["added"], osr["matched"], osr["missing"], osr["files"]) == ([reserved.name], 1, [], 2)
    with pytest.raises(LdsError) as e:  # a Safari snapshot (fonts.faces None): no font file to match, not "all found"
        await fonts.import_system(lib, [], dirs=dirs)
    assert e.value.code == "snapshot_without_font_files"
    (system / "notes.ttf").write_text("not a font")
    with pytest.raises(LdsError):
        await lib.add_file(system / "notes.ttf")
    import unicodedata  # macOS names its files decomposed: the voiced marks stay (they were "_")

    assert fonts.safe_name(unicodedata.normalize("NFD", "ヒラギノ角ゴシック W3.ttc")) == "ヒラギノ角ゴシック W3.ttc"
