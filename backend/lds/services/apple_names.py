"""The names an Apple device's system gives its cameras, microphones and speakers, in the language the profile runs in
(a captured iPhone's "Přední fotoaparát" is "Front Camera" for an English exit, "Caméra avant" for a French one), and
WebKit's own "Default" word: a person's device shows them in its system language, which is the browser's.

apple_device_names.json holds the systems' own strings (scripts/apple_device_names.py) of iOS 27, 26, 18 and macOS 27,
26, 15: a captured name is recognised in the version that has it, in any language, and written in the profile's from
that same version (macOS 26 writes "Камера MacBook Air", macOS 27 "Камера (MacBook Air)"). A name no Apple table has
(Android's "camera 1, facing front", a USB camera) stays as captured, as those systems do not translate it."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

TEMPLATE = "%@"
# Chrome on a Mac adds the transport (core_audio_util_mac.cc TransportTypeToString, in English) or a camera's USB model
CHROME_SUFFIX = re.compile(
    r"^(.+?)( \((?:[0-9a-fA-F]{4}:[0-9a-fA-F]{4}|Built-in|Aggregate|AutoAggregate|Virtual|PCI|USB|FireWire|Bluetooth"
    r"|Bluetooth LE|HDMI|DisplayPort|AirPlay|AVB|Thunderbolt)\))$"
)
LATIN_AMERICA_SPANISH = "es_419"
SYSTEMS = ("ios", "macos")


@cache
def _data() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(Path(__file__).with_name("apple_device_names.json").read_text(encoding="utf-8"))
    return data


@cache
def _index(system: str) -> tuple[dict[str, list[tuple[str, str]]], list[tuple[re.Pattern[str], str, str]]]:
    """A system's strings: exact names -> [(dataset, key)], newest dataset first; templates ("Mikrofon %@") as
    patterns."""
    exact: dict[str, list[tuple[str, str]]] = {}
    templates: list[tuple[re.Pattern[str], str, str]] = []
    for dataset, strings in _data()["strings"].items():  # the file lists each system's newest version first
        if not dataset.startswith(system):
            continue
        for key, langs in strings.items():
            if key.startswith("WebCore.framework:"):
                continue  # the "Default" word, not a device
            for text in langs.values():
                if TEMPLATE in text:
                    head, _, tail = text.partition(TEMPLATE)
                    templates.append((re.compile(re.escape(head) + "(.+)" + re.escape(tail)), dataset, key))
                elif (dataset, key) not in exact.setdefault(text, []):
                    exact[text].append((dataset, key))
    return exact, templates


def lproj(language: str | None, have: dict[str, str]) -> str | None:
    """The language of `have` (a string's translations by Apple's .lproj names) a system set to the BCP 47 tag
    `language` uses: its region's own (en_GB, fr_CA, zh_TW, pt_PT), Latin America's Spanish, else the language's;
    None where Apple has no translation (the system then runs in English)."""
    if not language:
        return None
    parts = language.replace("_", "-").split("-")
    base = parts[0].lower()
    region = next((p.upper() for p in parts[1:] if len(p) == 2 and p.isalpha()), "")
    script = next((p.title() for p in parts[1:] if len(p) == 4), "")
    base = {"nb": "no", "nn": "no", "iw": "he", "in": "id"}.get(base, base)
    if base == "zh":
        region = region or {"Hant": "TW"}.get(script, "CN")
        region = {"MO": "HK", "SG": "CN"}.get(region, region)
    candidates = [f"{base}_{region}"] if region else []
    if base == "pt" and region not in {"", "BR"}:
        candidates.append("pt_PT")  # Portugal's and Africa's Portuguese; "pt" is Brazil's
    if base == "es" and region not in {"", "ES"}:
        candidates.append(LATIN_AMERICA_SPANISH)
    candidates.append(base)
    return next((c for c in candidates if c in have), None)


def _write(dataset: str, key: str, language: str, arg: str | None = None) -> str | None:
    have = _data()["strings"][dataset].get(key) or {}
    text = have.get(lproj(language, have) or "en")
    if not isinstance(text, str) or (arg is None) != (TEMPLATE not in text):
        return None
    return text.replace(TEMPLATE, arg) if arg is not None else text


def _translate(label: str, language: str, system: str, templates: bool = True) -> str | None:
    exact, patterns = _index(system)
    for dataset, key in exact.get(label, ()):
        if (out := _write(dataset, key, language)) is not None:
            return out
    for pattern, dataset, key in patterns if templates else ():
        if (m := pattern.fullmatch(label)) and (out := _write(dataset, key, language, m[1])) is not None:
            return out
    return None


def device_name(label: str, language: str | None, system: str) -> str:
    """`label` (a captured camera, microphone or speaker name of a device running `system`, "ios" or "macos") as the
    device shows it in `language`; unchanged where the system's tables do not have it or no language is set."""
    if not language or not label or system not in SYSTEMS:
        return label
    if (out := _translate(label, language, system, templates=False)) is not None:
        return out
    m = CHROME_SUFFIX.fullmatch(label)  # Chrome's transport or USB model after the system's name
    if m and (out := _translate(m[1], language, system)) is not None:
        return out + m[2]
    if (out := _translate(label, language, system)) is not None:
        return out
    if " " in label and system == "ios":  # iOS 18 Safari: the model, then the microphone ("iPhone Микрофон")
        _, _, rest = label.partition(" ")
        for dataset, key in _index(system)[0].get(rest, ()):
            model, mic = _write(dataset, "VirtualAudio.plugin:prec", language), _write(dataset, key, language)
            if key == "VirtualAudio.plugin:pmbi" and model and mic:
                return f"{model} {mic}"
    return label


def facing(label: str, system: str = "ios") -> str | None:
    """Which way the camera Apple named `label` (in any language) looks: "user" for its "Front ..." cameras,
    "environment" for "Back ...", None for another name (a capture that measured no facing for it)."""
    for _dataset, key in _index(system)[0].get(label, ()) if system in SYSTEMS else ():
        name = key.partition(":")[2]
        if name.startswith(("Front ", "Back ")):
            return "user" if name.startswith("Front ") else "environment"
    return None


def default_word(language: str | None, system: str = "ios") -> str:
    """WebKit's word for the default speaker ("Default - Speaker") in `language` (its WebCore table): Safari writes it
    in the system's language. `system`: "ios" or "macos"."""
    dataset = next(d for d in _data()["strings"] if d.startswith(system))
    return _write(dataset, "WebCore.framework:Default", language or "en") or "Default"
