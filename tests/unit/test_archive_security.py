import io
import tarfile
import zipfile

import pytest

from lds.core.errors import LdsError
from lds.services.archive import SafeZip, extract_tar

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
