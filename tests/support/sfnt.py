"""A TrueType/OpenType font file under another family name (its 'name' table replaced), for font tests that need a
family a font file itself names, e.g. "Times" (Chrome on macOS keys a metric rule on it): the glyphs stay those of
the original file."""

import struct


def _checksum(data: bytes) -> int:
    data += b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def _name_table(family: str, style: str = "Regular") -> bytes:
    records = {
        1: family,
        2: style,
        4: f"{family} {style}" if style != "Regular" else family,
        6: family.replace(" ", ""),
    }
    strings = b""
    out = []
    for name_id, text in records.items():
        raw = text.encode("utf-16-be")
        out.append(struct.pack(">6H", 3, 1, 0x409, name_id, len(raw), len(strings)))  # Windows, Unicode BMP, en-US
        strings += raw
    header = struct.pack(">3H", 0, len(out), 6 + 12 * len(out))
    return header + b"".join(out) + strings


def renamed(font: bytes, family: str, weight: int | None = None) -> bytes:
    """`font` (a single-face sfnt) with only `family` in its name table (and `weight` as its OS/2 usWeightClass),
    every checksum recomputed."""
    version, num = struct.unpack(">4sH", font[:6])
    tables = {}
    for i in range(num):
        tag, _sum, offset, length = struct.unpack(">4sIII", font[12 + 16 * i : 28 + 16 * i])
        tables[tag] = font[offset : offset + length]
    tables[b"name"] = _name_table(family)
    if weight is not None:
        tables[b"OS/2"] = tables[b"OS/2"][:4] + struct.pack(">H", weight) + tables[b"OS/2"][6:]
    if b"head" in tables:  # checkSumAdjustment is recomputed below
        tables[b"head"] = tables[b"head"][:8] + b"\0\0\0\0" + tables[b"head"][12:]
    tags = sorted(tables)
    entry = 1 << (len(tags).bit_length() - 1)
    head = struct.pack(">4sHHHH", version, len(tags), entry * 16, entry.bit_length() - 1, len(tags) * 16 - entry * 16)
    offset = 12 + 16 * len(tags)
    directory, body = b"", b""
    for tag in tags:
        data = tables[tag]
        directory += struct.pack(">4sIII", tag, _checksum(data), offset + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    out = bytearray(head + directory + body)
    if b"head" in tables:
        at = 12 + 16 * len(tags) + sum(len(tables[t]) + (-len(tables[t]) % 4) for t in tags[: tags.index(b"head")])
        out[at + 8 : at + 12] = struct.pack(">I", (0xB1B0AFBA - _checksum(bytes(out))) & 0xFFFFFFFF)
    return bytes(out)
