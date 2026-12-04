"""navigator.keyboard.getLayoutMap() of each OS's keyboard layouts, as Chrome computes it, for
backend/lds/runtime/browser/keyboard_layouts.json (lds.runtime.browser.emulation.keyboard_layout: a profile without a
captured layout gets its language's).

    python scripts/keyboard_layouts.py windows OUT.json   on Windows: each layout's tables, as
                                                          ui/events/keycodes/dom/dom_keyboard_layout_map_win.cc reads
                                                          them (MapVirtualKeyEx and ToUnicodeEx with no key down)
    python scripts/keyboard_layouts.py xkb OUT.json       on Linux: libxkbcommon's (the evdev rules, pc105), each
                                                          key's first level, as the Ozone layout engine (Chrome on a
                                                          Wayland session; under X11 Chrome 158 has a US stub)
    python scripts/keyboard_layouts.py merge WIN XKB OUT  the data file

Chrome's map (dom_keyboard_layout.cc): the writing-system keys a layout gives a character, a dead key as its spacing
character (Windows hands it; XKB's dead_* keysyms below), the Japanese layout's IntlYen as ¥ and its Backquote as
半角/全角 where the keyboard has the key, the Korean one's IntlBackslash as ₩. Each layout's Shift level too, which the
agent types with. Run with Python's -I; it writes only OUT."""

from __future__ import annotations

import json
import sys

# kWritingSystemKeyDomCodes (ui/events/keycodes/dom/dom_keyboard_layout.h) with their Windows scan code and XKB
# keycode (dom_code_data.inc)
KEYS = {
    "Backquote": (0x29, 49), "Digit1": (0x02, 10), "Digit2": (0x03, 11), "Digit3": (0x04, 12), "Digit4": (0x05, 13),
    "Digit5": (0x06, 14), "Digit6": (0x07, 15), "Digit7": (0x08, 16), "Digit8": (0x09, 17), "Digit9": (0x0A, 18),
    "Digit0": (0x0B, 19), "Minus": (0x0C, 20), "Equal": (0x0D, 21), "IntlYen": (0x7D, 132), "KeyQ": (0x10, 24),
    "KeyW": (0x11, 25), "KeyE": (0x12, 26), "KeyR": (0x13, 27), "KeyT": (0x14, 28), "KeyY": (0x15, 29),
    "KeyU": (0x16, 30), "KeyI": (0x17, 31), "KeyO": (0x18, 32), "KeyP": (0x19, 33), "BracketLeft": (0x1A, 34),
    "BracketRight": (0x1B, 35), "Backslash": (0x2B, 51), "KeyA": (0x1E, 38), "KeyS": (0x1F, 39), "KeyD": (0x20, 40),
    "KeyF": (0x21, 41), "KeyG": (0x22, 42), "KeyH": (0x23, 43), "KeyJ": (0x24, 44), "KeyK": (0x25, 45),
    "KeyL": (0x26, 46), "Semicolon": (0x27, 47), "Quote": (0x28, 48), "IntlBackslash": (0x56, 94), "KeyZ": (0x2C, 52),
    "KeyX": (0x2D, 53), "KeyC": (0x2E, 54), "KeyV": (0x2F, 55), "KeyB": (0x30, 56), "KeyN": (0x31, 57),
    "KeyM": (0x32, 58), "Comma": (0x33, 59), "Period": (0x34, 60), "Slash": (0x35, 61), "IntlRo": (0x73, 97),
}  # fmt: skip
COMBINING = {0x0300: "`", 0x0301: "'", 0x0302: "^", 0x0303: "~", 0x0308: "¨"}  # kCombiningKeyMapping

# A language's keyboard: Windows' default input profile of the locale (New-WinUserLanguageList's first input method,
# Microsoft's "Default Input Profiles"; of the tag with CLDR's likely script, az-Latn-AZ, sr-Latn-ME; Swiss French in
# Luxembourg) and the XKB layout of its country; a locale missing here takes its language's ("fr" for fr-BF), then US
# English (the languages whose own layout is not ASCII-capable: Chrome takes the user's Latin layout, US). Every exit
# locale (exit_locale) Windows has a profile for agrees, checked on Windows Server 2025.
LAYOUTS = {
    "en-US": ("00000409", "us"), "en-GB": ("00000809", "gb"), "en-IE": ("00001809", "ie"),
    "fr": ("0000040C", "fr"), "fr-BE": ("0000080C", "be"), "fr-CA": ("00001009", "ca"), "fr-CH": ("0000100C", "ch(fr)"),
    "de": ("00000407", "de"), "de-AT": ("00000407", "at"), "de-CH": ("00000807", "ch"), "it": ("00000410", "it"),
    "es": ("0000080A", "latam"), "es-ES": ("0000040A", "es"), "pt": ("00000816", "pt"), "pt-BR": ("00000416", "br"),
    "nl": ("00020409", "us(intl)"), "nl-BE": ("00000813", "be"), "sv": ("0000041D", "se"), "fi": ("0000040B", "fi"),
    "nb": ("00000414", "no"), "da": ("00000406", "dk"), "is": ("0000040F", "is"), "tr": ("0000041F", "tr"),
    "pl": ("00000415", "pl"), "cs": ("00000405", "cz"), "sk": ("0000041B", "sk"), "hu": ("0000040E", "hu"),
    "ro": ("00010418", "ro(std)"), "hr": ("0000041A", "hr"), "sl": ("00000424", "si"), "et": ("00000425", "ee"),
    "lv": ("00020426", "lv"), "lt": ("00010427", "lt"), "ja": ("00000411", "jp"), "ko": ("00000412", "kr"),
    "fr-LU": ("0000100C", "ch(fr)"), "de-LI": ("00000807", "ch"), "es-EA": ("0000040A", "es"),
    "es-IC": ("0000040A", "es"), "ca": ("0000040A", "es(cat)"), "no": ("00000414", "no"), "fo": ("00000406", "fo"),
    "kl": ("00000406", "dk"), "sq": ("0000041C", "al"), "mt": ("0000043A", "mt"), "tk": ("00000442", "tm"),
    "wo": ("00000488", "sn"), "gn": ("00000474", "latam"), "az": ("0000042C", "az"), "bs": ("0000041A", "ba"),
    "sr-ME": ("0000081A", "me"), "ha": ("00000468", "ng(hausa)"),
}  # fmt: skip
US = ("00000409", "us")


WCH_NONE, WCH_DEAD, WCH_LGTR = 0xF000, 0xF001, 0xF002
# Japanese's and Korean's layout DLLs only dispatch (KbdLayerRealDllFile) to the tables of the PC keyboard type
# i8042prt's LayerDriver JPN/KOR names: those a PC there has, a JIS 106/109-key keyboard in Japan and Windows' own
# default, the Korean 101-key type 1, in Korea
REAL_DLL = {"00000411": "KBD106.DLL", "00000412": "KBD101A.DLL"}


def shown(c: int) -> str | None:
    """GetMap's string of a key's character: a combining accent as its printable one (kCombiningKeyMapping), any other
    combining character and a control character not at all."""
    if 0x300 <= c <= 0x36F:
        return COMBINING.get(c)
    return chr(c) if c >= 0x20 else None


def windows() -> dict[str, dict[str, dict[str, str]]]:
    """Each layout's own tables (the KBDTABLES ToUnicodeEx reads; a session without a window station, as SSH's,
    cannot load layouts with LoadKeyboardLayoutW): the scan code's virtual key (none for 0xFF, as MapVirtualKeyEx),
    its character with no modifier down (getLayoutMap) and with Shift (what the agent types with it), a dead key's
    spacing character from the row after it."""
    import ctypes
    import winreg

    u8 = lambda addr: ctypes.c_ubyte.from_address(addr).value  # noqa: E731
    u16 = lambda addr: ctypes.c_uint16.from_address(addr).value  # noqa: E731
    ptr = lambda addr: ctypes.c_void_p.from_address(addr).value  # noqa: E731

    def level(modifiers: int, vk_tables: int, bits: int) -> dict[int, str]:
        # MODIFIERS {pVkToBit, wMaxModBits, ModNumber[]}: the column of a modifier state (0 none, 1 Shift)
        column, chars, row = u8(modifiers + 10 + bits), {}, vk_tables
        while ptr(row):  # VK_TO_WCHAR_TABLE {pVkToWchars, nModifications, cbSize}, up to a null one
            entry, n, size = ptr(row), u8(row + 8), u8(row + 9)
            # VK_TO_WCHARSn {VirtualKey, Attributes, wch[n]}, up to a VirtualKey 0
            while (vk := u8(entry)) != 0:
                wch = u16(entry + 2 + 2 * column) if column < n else WCH_NONE
                if vk != 0xFF and vk not in chars and wch not in (WCH_NONE, WCH_LGTR):
                    if wch == WCH_DEAD:  # its spacing character: the same column of the next (0xFF) row
                        wch = u16(entry + size + 2 + 2 * column)
                    chars[vk] = chr(wch)
                entry += size
            row += 16
        return chars

    out: dict[str, dict[str, dict[str, str]]] = {"windows": {}, "windows_shift": {}}
    for klid in sorted({w for w, _ in [*LAYOUTS.values(), US]}):
        name = REAL_DLL.get(klid)
        if name is None:
            key = rf"SYSTEM\CurrentControlSet\Control\Keyboard Layouts\{klid}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
                name = winreg.QueryValueEx(k, "Layout File")[0]
        dll = ctypes.WinDLL(name)
        dll.KbdLayerDescriptor.restype = ctypes.c_void_p
        tables = dll.KbdLayerDescriptor()
        modifiers, vk_tables, vsc_to_vk, max_vsc = ptr(tables), ptr(tables + 8), ptr(tables + 48), u8(tables + 56)
        plain, shifted = level(modifiers, vk_tables, 0), level(modifiers, vk_tables, 1)
        japanese, korean = klid == "00000411", klid == "00000412"
        got, up = {}, {}
        for code, (scan, _) in KEYS.items():
            vk = u16(vsc_to_vk + 2 * scan) & 0xFF if scan < max_vsc else 0
            if vk in (0, 0xFF):  # MapVirtualKeyEx gives 0: Chrome has no key, before its Japanese and Korean cases
                continue
            if japanese and code == "IntlYen":
                got[code] = "¥"
            elif japanese and code == "Backquote":
                got[code] = "半角/全角"  # Chrome's hankaku/zenkaku placeholder string
            elif korean and code == "IntlBackslash":
                got[code] = "₩"
            elif (ch := shown(ord(plain.get(vk, "\0")))) is not None:
                got[code] = ch
            if (ch := shifted.get(vk, "\0")) >= " ":
                up[code] = ch
        out["windows"][klid], out["windows_shift"][klid] = got, up
    return out


# XKB's dead keysyms: Ozone's DomKey of a dead key is its combining character (keyboard_code_conversion_xkb.cc), which
# GetMap shows as kCombiningKeyMapping's printable one; the other dead keysyms give combining characters GetMap leaves
# out, but for these four
DEAD = {
    "dead_grave": 0x300, "dead_acute": 0x301, "dead_circumflex": 0x302, "dead_tilde": 0x303, "dead_diaeresis": 0x308,
    "dead_voiced_sound": 0x3099, "dead_semivoiced_sound": 0x309A, "dead_currency": 0xA4, "dead_greek": 0x37E,
}  # fmt: skip


def xkb() -> dict[str, dict[str, dict[str, str]]]:
    """Each layout's keymap as Ozone's XKB layout engine looks a key up: the first level's keysym (Zenkaku_Hankaku as
    Chrome's hankaku/zenkaku placeholder string, a dead key's character, else its character) and the Shift level's
    character (what the agent types with it)."""
    import ctypes

    lib = ctypes.CDLL("libxkbcommon.so.0")

    class Names(ctypes.Structure):
        _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]

    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.argtypes = [ctypes.c_void_p, ctypes.POINTER(Names), ctypes.c_int]
    lib.xkb_keymap_mod_get_index.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.xkb_keymap_mod_get_index.restype = ctypes.c_uint32
    lib.xkb_state_new.restype = ctypes.c_void_p
    lib.xkb_state_new.argtypes = [ctypes.c_void_p]
    lib.xkb_state_update_mask.argtypes = [ctypes.c_void_p, *[ctypes.c_uint32] * 6]
    lib.xkb_state_key_get_one_sym.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.xkb_state_key_get_one_sym.restype = ctypes.c_uint32
    lib.xkb_keysym_to_utf32.argtypes = [ctypes.c_uint32]
    lib.xkb_keysym_to_utf32.restype = ctypes.c_uint32
    lib.xkb_keysym_get_name.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
    ctx = lib.xkb_context_new(0)
    out: dict[str, dict[str, dict[str, str]]] = {"xkb": {}, "xkb_shift": {}}
    for name in sorted({x for _, x in [*LAYOUTS.values(), US]}):
        layout, _, variant = name.rstrip(")").partition("(")
        names = Names(b"evdev", b"pc105", layout.encode(), variant.encode() or None, None)
        keymap = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
        if not keymap:
            raise SystemExit(f"no XKB layout {name}")
        state, got, up = lib.xkb_state_new(keymap), {}, {}
        shift = 1 << lib.xkb_keymap_mod_get_index(keymap, b"Shift")
        for code, (_, keycode) in KEYS.items():
            lib.xkb_state_update_mask(state, 0, 0, 0, 0, 0, 0)
            sym = lib.xkb_state_key_get_one_sym(state, keycode)
            buf = ctypes.create_string_buffer(64)
            lib.xkb_keysym_get_name(sym, buf, 64)
            if buf.value == b"Zenkaku_Hankaku":
                got[code] = "半角/全角"
            elif (ch := shown(DEAD.get(buf.value.decode()) or lib.xkb_keysym_to_utf32(sym))) is not None:
                got[code] = ch
            lib.xkb_state_update_mask(state, shift, 0, 0, 0, 0, 0)
            if (ch := lib.xkb_keysym_to_utf32(lib.xkb_state_key_get_one_sym(state, keycode))) >= 0x20:
                up[code] = chr(ch)
        out["xkb"][name], out["xkb_shift"][name] = got, up
    return out


def merge(win: str, x: str) -> dict[str, object]:
    return {
        "source": (
            "scripts/keyboard_layouts.py: Windows' layouts read on Windows Server 2025 as Chrome reads them "
            "(dom_keyboard_layout_map_win.cc), XKB's from libxkbcommon (the evdev rules, pc105) as Chrome's Ozone "
            "layout engine; by locale: Microsoft's default input profile, the country's XKB layout"
        ),
        "locales": {tag: list(v) for tag, v in LAYOUTS.items()},
        "us": list(US),
        **json.load(open(win, encoding="utf-8")),
        **json.load(open(x, encoding="utf-8")),
    }


def main() -> None:
    cmd, *args = sys.argv[1:]
    doc = windows() if cmd == "windows" else xkb() if cmd == "xkb" else merge(args[0], args[1])
    with open(args[-1], "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


if __name__ == "__main__":
    main()
