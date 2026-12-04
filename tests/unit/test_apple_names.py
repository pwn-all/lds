"""lds.services.apple_names: a captured Apple device's camera, microphone and speaker names in the profile's language,
from the systems' own strings (Czech iPhones, a Russian Mac and iPhone)."""

from lds.services import apple_names
from lds.services.apple_names import default_word, device_name


def test_an_iphones_names_in_another_language():
    assert device_name("Přední fotoaparát", "en-US", "ios") == "Front Camera"
    assert device_name("Přední fotoaparát", "fr-FR", "ios") == "Caméra avant"
    assert device_name("Zadní duální širokoúhlý fotoaparát", "ru-RU", "ios") == "Задняя двойная широкоугольная камера"
    assert device_name("Mikrofon iPhonu", "ru-RU", "ios") == "Микрофон iPhone"
    assert device_name("Reproduktor", "de-DE", "ios") == "Lautsprecher"
    assert device_name("Receiver", "cs-CZ", "ios") == "Receiver"  # Apple keeps it English in Czech, as captured
    assert device_name("Receiver", "ru-RU", "ios") == "Приемник"
    assert device_name("iPhone Микрофон", "de-DE", "ios") == "iPhone Mikrofon"  # iOS 18 Safari's model + microphone


def test_a_macs_names_follow_its_version():
    # macOS 26: "Камера MacBook Air"; macOS 27 writes "Камера (MacBook Air)", from its own table
    assert device_name("Камера MacBook Air", "en-US", "macos") == "MacBook Air Camera"
    assert device_name("Камера Обзора стола MacBook Air", "en-GB", "macos") == "MacBook Air Desk View Camera"
    assert device_name("Микрофон MacBook Air", "de-DE", "macos") == "MacBook Air-Mikrofon"
    assert device_name("Динамики MacBook Air", "cs-CZ", "macos") == "Reproduktory MacBook Air"
    assert device_name("Камера (MacBook Air)", "en-US", "macos") == "MacBook Air Camera"
    # Chrome's transport and USB model stay as Chrome writes them, in English
    assert device_name("Микрофон MacBook Air (Built-in)", "de-DE", "macos") == "MacBook Air-Mikrofon (Built-in)"
    assert device_name("Камера MacBook Air (0000:0001)", "fr-FR", "macos") == "Caméra du MacBook Air (0000:0001)"


def test_names_no_apple_table_has_stay():
    for label in ("camera 1, facing front", "Speakerphone", "Headset earpiece", "Microphone Array (Realtek(R) Audio)"):
        assert device_name(label, "fr-FR", "ios") == label
    assert device_name("Microphone", "cs-CZ", "macos") == "Microphone"  # macOS has no bare "Microphone"
    assert device_name("Přední fotoaparát", "fr-FR", "android") == "Přední fotoaparát"
    assert device_name("Přední fotoaparát", None, "ios") == "Přední fotoaparát"
    assert device_name("Přední fotoaparát", "sr-RS", "ios") == "Front Camera"  # no Serbian iOS: it runs in English


def test_the_language_apple_uses():
    have = dict.fromkeys(["en", "en_GB", "es", "es_419", "pt", "pt_PT", "zh_CN", "zh_TW", "zh_HK", "no", "fr_CA"])
    assert [apple_names.lproj(t, have) for t in ("en-GB", "en-NZ", "es-ES", "es-MX", "pt-BR", "pt-AO", "zh-CN",
                                                  "zh-Hant", "zh-MO", "nb-NO", "fr-CA", "fr-FR", "ka-GE")] == [
        "en_GB", "en", "es", "es_419", "pt", "pt_PT", "zh_CN", "zh_TW", "zh_HK", "no", "fr_CA", None, None]  # fmt: skip


def test_webkits_default_word():
    assert default_word("cs-CZ", "ios") == "Výchozí"  # "Výchozí - Reproduktor" on the Czech iPhones
    assert default_word("ru-RU", "macos") == "По умолчанию"  # macOS 26, an ordinary space
    assert default_word("ka-GE", "ios") == "Default"
    assert default_word(None) == "Default"


def test_a_cameras_facing_from_its_apple_name():
    # an iPhone 18 Pro Max: the capture measured six of its eight cameras, not the telephoto one
    assert apple_names.facing("Zadní fotoaparát s\u00a0teleobjektivem") == "environment"
    assert apple_names.facing("Přední fotoaparát") == "user"
    assert apple_names.facing("Камера на задней панели") == "environment"
    assert apple_names.facing("Камера MacBook Air", "macos") is None
    assert apple_names.facing("camera 0, facing back") is None
