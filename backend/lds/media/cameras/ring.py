"""The live camera's ring of JPEG frames (Chromium patch 0069 LdsVideoRing, WebKit 0064 LDSVideoRing read it).

Little-endian: 0 "LDSV", 4 u32 version 1, 8 u32 width, 12 u32 height, 16 u32 fps, 20 u32 slots, 24 u32 slot bytes,
28 u32 0, 32 u64 frames published (stored after the frame), 40 a table of slots x {u64 frame number, u32 JPEG size,
u32 0}, then the slots' JPEGs. Frame n (from 1) goes into slot (n - 1) % slots. Memory-mapped on both sides: no pipe,
socket or server, every OS. A black frame is published at once, so an engine opening the camera always has a picture.
"""

from __future__ import annotations

import mmap
import struct
from pathlib import Path

HEADER = struct.Struct("<4sIIIIIII")
PUBLISHED = 32
TABLE = 40
SLOT = struct.Struct("<QII")


class VideoRing:
    def __init__(self, path: Path, width: int, height: int, fps: float, black: bytes, slots: int = 3) -> None:
        self.slots = slots
        # a JPEG of the camera's size is smaller than the raw frame; the margin covers tiny frames' headers
        self.slot_bytes = width * height * 3 // 2 + 65536
        self.data = TABLE + SLOT.size * slots
        size = self.data + slots * self.slot_bytes
        tmp = path.with_suffix(".tmp")
        with tmp.open("w+b") as f:
            f.truncate(size)
            self.map = mmap.mmap(f.fileno(), size)
        HEADER.pack_into(self.map, 0, b"LDSV", 1, width, height, round(fps), slots, self.slot_bytes, 0)
        self.published = 0
        self.write(black)
        self.map.close()  # Windows renames no file a mapping holds
        tmp.replace(path)  # complete before an engine can open it
        with path.open("r+b") as f:
            self.map = mmap.mmap(f.fileno(), size)  # its own handle: the file may close

    def write(self, jpeg: bytes) -> bool:
        """Publish a frame; False (skipped) when it does not fit a slot."""
        if len(jpeg) > self.slot_bytes:
            return False
        n = self.published + 1
        slot = (n - 1) % self.slots
        at = self.data + slot * self.slot_bytes
        self.map[at : at + len(jpeg)] = jpeg
        SLOT.pack_into(self.map, TABLE + SLOT.size * slot, n, len(jpeg), 0)
        # after the frame: a reader trusts what is published. shortcut: Python has no release fence; x86 keeps stores in
        # order, a weakly ordered CPU (ARM) could rarely show a frame before all of it is there (one torn frame);
        # upgrade: publish through a native helper with a release store if that is ever seen.
        struct.pack_into("<Q", self.map, PUBLISHED, n)
        self.published = n
        return True

    def set_fps(self, fps: float) -> None:
        struct.pack_into("<I", self.map, 16, round(fps))

    def close(self) -> None:
        self.map.close()
