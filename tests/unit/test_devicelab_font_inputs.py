"""Bounds on font files supplied to the library."""

import struct

import pytest

from lds.core.errors import NotFound
from lds.devicelab import fonts


def test_a_collection_cannot_expand_one_directory_many_times():
    # Two faces pointing at the same directory, including the same head and maxp.
    header = struct.pack(">4sII2I", b"ttcf", 0x10000, 2, 20, 20)
    face = struct.pack(">4s4H", b"true", 3, 0, 0, 0)
    tables = b"".join(struct.pack(">4sIII", tag, 0, 80, length)
                      for tag, length in ((b"head", 54), (b"maxp", 6), (b"hvgl", 8)))
    assert fonts.hvgl_readable(header + face + tables + bytes(54)) is None
    assert fonts.hvgl_readable(struct.pack(">4sII", b"ttcf", 0x10000, 0)) is None


def test_a_library_link_does_not_import_or_serve_an_external_file(tmp_path):
    library = fonts.FontLibrary(tmp_path)
    source = tmp_path / "other.ttf"
    source.write_bytes(b"outside")
    (library.dir / "link.ttf").symlink_to(source)
    with pytest.raises(NotFound):
        library.path("link.ttf")
    assert fonts.digests(library.dir) == {}
    assert fonts.platforms(library.dir) == {}


async def test_uploaded_font_names_fit_the_filesystem_and_remain_addressable(tmp_path, monkeypatch):
    library = fonts.FontLibrary(tmp_path)

    async def faces(path):
        return [{"family": "Test"}]

    monkeypatch.setattr(library, "faces", faces)
    for stem in ("界" * 110, "a" * 116):
        for _ in range(2):
            entry = await library.add(stem + ".ttf", b"\0\1\0\0")
            name = entry["name"]
            assert len(name) <= 120 and len(name.encode()) <= 255 and name.endswith(".ttf")
            assert library.path(name).read_bytes() == b"\0\1\0\0"
    assert len(list(library.dir.glob("*.ttf"))) == 4
