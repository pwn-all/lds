import gzip
import io
import struct
import tarfile
import zipfile

import pytest

from lds.core.errors import LdsError
from lds.services.archive import SafeZip, extract_tar
from lds.services.runtime_imports import extract_runtime

ALLOWED = {"manifest.json", "profile.json"}


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode:
                info.external_attr = mode << 16
            z.writestr(info, data)
    return buf.getvalue()


@pytest.mark.parametrize("entries,code", [
    ([("../evil.json", b"x", 0)], "path_traversal"),
    ([("/etc/profile.json", b"x", 0)], "path_traversal"),
    ([("a\\..\\b", b"x", 0)], "path_traversal"),
    ([("profile.json", b"/etc/passwd", 0o120777)], "archive_link"),
    ([("payload.sh", b"#!/bin/sh", 0)], "unexpected_file"),
    ([("profile.json", b"\0" * (50 << 20), 0)], "zip_bomb"),
])
def test_zip_rejections(entries, code):
    with pytest.raises(LdsError) as e:
        SafeZip(make_zip(entries), allowed=ALLOWED, max_total=1 << 30)
    assert e.value.code == code


def test_zip_total_size_limit():
    data = make_zip([("profile.json", b"x" * 2048, 0), ("manifest.json", b"y" * 2048, 0)])
    with pytest.raises(LdsError) as e:
        SafeZip(data, allowed=ALLOWED, max_total=3000)
    assert e.value.code == "archive_too_large"


def make_tar(path, members):
    with tarfile.open(path, "w:gz") as t:
        for name, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "sym":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/shadow"
                t.addfile(info)
            else:
                info.size = 3
                t.addfile(info, io.BytesIO(b"abc"))


@pytest.mark.parametrize("members,code", [([("Default/x", "sym")], "archive_link"),
                                          ([("../../escape", "file")], "archive_unsafe")])
def test_tar_rejections(tmp_path, members, code):
    make_tar(tmp_path / "t.tar.gz", members)
    with pytest.raises(LdsError) as e:
        extract_tar(tmp_path / "t.tar.gz", tmp_path / "out", max_bytes=1 << 20)
    assert e.value.code == code
    assert not (tmp_path / "escape").exists()


def test_tar_absolute_member_lands_inside_destination(tmp_path):
    make_tar(tmp_path / "t.tar.gz", [("/abs/file", "file")])
    extract_tar(tmp_path / "t.tar.gz", tmp_path / "out", max_bytes=1 << 20)  # 'data' filter strips the slash
    assert (tmp_path / "out" / "abs" / "file").read_bytes() == b"abc"


def test_tar_checksums_and_size(tmp_path):
    make_tar(tmp_path / "t.tar.gz", [("Default/Cookies", "file")])
    with pytest.raises(LdsError) as e:
        extract_tar(tmp_path / "t.tar.gz", tmp_path / "o1", max_bytes=1 << 20, expected={"Default/Cookies": "00"})
    assert e.value.code == "integrity"
    with pytest.raises(LdsError) as e:
        extract_tar(tmp_path / "t.tar.gz", tmp_path / "o2", max_bytes=2)
    assert e.value.code == "archive_too_large"


def test_zip_rejects_lzma_duplicates_and_corrupt_entries(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_LZMA) as z:
        z.writestr("profile.json", b"\0" * (2 << 20))
    raw = bytearray(buf.getvalue())
    cd = raw.index(b"PK\x01\x02")
    struct.pack_into("<I", raw, 22, 100)
    struct.pack_into("<I", raw, cd + 24, 100)
    with pytest.raises(LdsError) as e:
        SafeZip(bytes(raw), allowed=ALLOWED, max_total=1024, max_member=1024)
    assert e.value.code == "bad_zip"

    dup = io.BytesIO()
    with zipfile.ZipFile(dup, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("profile.json", b"{}")
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("profile.json", b"{}")
    with pytest.raises(LdsError) as e:
        SafeZip(dup.getvalue(), allowed=ALLOWED, max_total=1 << 20)
    assert e.value.code == "bad_zip"

    bad = bytearray(make_zip([("profile.json", b'{"name":"ok"}', 0)]))
    struct.pack_into("<I", bad, 14, 0xDEADBEEF)  # corrupt CRC-32
    cd = bad.index(b"PK\x01\x02")
    struct.pack_into("<I", bad, cd + 16, 0xDEADBEEF)
    sz = SafeZip(bytes(bad), allowed=ALLOWED, max_total=1 << 20)
    with pytest.raises(LdsError) as e:
        sz.read("profile.json")
    assert e.value.code == "bad_zip"
    with pytest.raises(LdsError) as e:
        sz.extract("profile.json", tmp_path)
    assert e.value.code == "bad_zip" and not (tmp_path / "profile.json").exists()


@pytest.mark.parametrize("runtime", [False, True])
@pytest.mark.parametrize("kind", [tarfile.REGTYPE, tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME])
def test_tar_rejects_oversized_headers_before_reading_body(tmp_path, runtime, kind):
    # Only the header is present. Reading the body would report a truncated archive instead.
    info = tarfile.TarInfo("large")
    info.type, info.size = kind, 7 << 30
    archive = tmp_path / "large.tar.gz"
    archive.write_bytes(gzip.compress(info.tobuf()))
    dest = tmp_path / "out"
    with pytest.raises(LdsError) as e:
        if runtime:
            extract_runtime(archive, dest)
        else:
            extract_tar(archive, dest, max_bytes=1024)
    assert e.value.code == "archive_too_large"
    assert not list(dest.iterdir())


@pytest.mark.parametrize("runtime", [False, True])
@pytest.mark.parametrize("invalid", ["encrypted", "short", "version"])
def test_invalid_zip_entries_return_archive_errors(tmp_path, runtime, invalid):
    data = bytearray(make_zip([("profile.json", b"{}", 0)]))
    cd = data.index(b"PK\x01\x02")
    if invalid == "encrypted":
        data[cd + 8] |= 1
    elif invalid == "version":
        data[cd + 6] = 99
    else:
        struct.pack_into("<I", data, cd + 24, 3)
    archive = tmp_path / "file.zip"
    archive.write_bytes(data)
    with pytest.raises(LdsError) as e:
        if runtime:
            extract_runtime(archive, tmp_path / "out")
        else:
            SafeZip(bytes(data), allowed=ALLOWED, max_total=1024).read("profile.json")
    assert e.value.code == ("bad_archive" if runtime else "bad_zip")


@pytest.mark.parametrize("names", [("dir/file", "./dir/file"), ("dir", "dir/file"), ("dir/file", "dir")])
def test_runtime_zip_rejects_conflicting_targets_before_writing(tmp_path, names):
    archive = tmp_path / "file.zip"
    archive.write_bytes(make_zip([(n, b"data", 0) for n in names]))
    with pytest.raises(LdsError) as e:
        extract_runtime(archive, tmp_path / "out")
    assert e.value.code == "bad_archive"
    assert not list((tmp_path / "out").iterdir())


def test_tar_checksums_only_apply_to_extracted_files(tmp_path):
    import hashlib

    (tmp_path / "other").write_bytes(b"abc")
    archive = tmp_path / "data.tar.gz"
    make_tar(archive, [("file", "file")])
    with pytest.raises(LdsError) as e:
        extract_tar(archive, tmp_path / "out", max_bytes=1024, expected={"../other": hashlib.sha256(b"abc").hexdigest()})
    assert e.value.code == "integrity"


def test_zip_cleanup_preserves_existing_file(tmp_path):
    data = make_zip([("profile.json", b"{}", 0)])
    existing = tmp_path / "profile.json"
    existing.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        SafeZip(data, allowed=ALLOWED, max_total=1024).extract("profile.json", tmp_path)
    assert existing.read_bytes() == b"original"
