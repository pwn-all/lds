import pytest

from lds.core.errors import LdsError
from lds.core.logging import SecretRedactor
from lds.importers.config_files import detect_format, parse_text, profile_from_doc, profiles_from_csv
from lds.security.crypto import decrypt_with_passphrase, encrypt_with_passphrase, hash_password, verify_password


def test_password_hash_roundtrip():
    h = hash_password("correct horse battery")
    assert verify_password("correct horse battery", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


def test_passphrase_bundle():
    doc = encrypt_with_passphrase(b"secret-data", "a long passphrase")
    assert decrypt_with_passphrase(doc, "a long passphrase") == b"secret-data"
    with pytest.raises(LdsError) as e:
        decrypt_with_passphrase(doc, "another passphrase")
    assert e.value.code == "bad_passphrase"
    doc["kdf"]["n"] = 2**30
    with pytest.raises(LdsError):
        decrypt_with_passphrase(doc, "a long passphrase")


def test_redactor_scrubs_keys_values_and_url_credentials():
    r = SecretRedactor()
    r.register("hunter22-secret")
    ev = r(None, "", {"event": "x hunter22-secret y", "password": "p", "url": "socks5://user:pw@host:1080",
                      "nested": {"token": "t", "ok": "v"}})
    assert ev["event"] == "x *** y"
    assert ev["password"] == "***"
    assert ev["url"] == "socks5://***@host:1080"
    assert ev["nested"] == {"token": "***", "ok": "v"}


def test_config_formats_and_conceptual_profile_example():
    yaml_doc = parse_text(b"schema_version: 1\nname: Android QA Profile\nruntime: android_avd\n"
                          b"device_template: android-avd-pixel\nstorage_mode: isolated\n"
                          b"auto_restore_snapshot: false\noffline_control_plane: true\n"
                          b"resource_limits: {cpu_cores: 4, ram_mb: 4096}\n", "yaml")
    p = profile_from_doc(yaml_doc)
    assert p.template_id == "android-avd-pixel" and p.runtime == "android_avd"
    assert p.resource_limits.ram_mb == 4096
    assert parse_text('name = "t"\n', "toml") == {"name": "t"}
    assert detect_format("x.YML") == "yaml"


def test_yaml_never_constructs_objects():
    with pytest.raises(LdsError):
        parse_text("!!python/object/apply:os.system ['echo pwned']", "yaml")


def test_csv_reports_errors_per_row():
    rows = parse_text("name,group_name,tags,timezone\nA,qa,a;b,Europe/Berlin\n,qa,,\nC,qa,,Nowhere/City\n", "csv")
    ok, errors = profiles_from_csv(rows)
    assert [n for n, _ in ok] == [2]
    assert ok[0][1].tags == ["a", "b"] and ok[0][1].environment.timezone == "Europe/Berlin"
    assert [e["row"] for e in errors] == [3, 4]


def test_stdlib_log_records_lose_tokens():
    import logging

    from lds.core.logging import _ScrubFilter

    rec = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, '%s - "WebSocket %s" [accepted]',
                            ("127.0.0.1:5", "/api/v1/ws?token=lds_SECRETVALUE&x=1"), None)
    _ScrubFilter().filter(rec)
    assert "lds_SECRETVALUE" not in rec.getMessage() and "token=***" in rec.getMessage()


def test_malformed_schema_version_and_ssh_config_raise_lds_error():
    from lds.importers.network_files import parse_ssh_config

    for bad_ver in ("abc", None, True, 2, 1.5, float("inf")):
        with pytest.raises(LdsError) as e:
            profile_from_doc({"schema_version": bad_ver, "name": "x"})
        assert e.value.code == "schema_version"

    for bad_ssh in ('Host "unterminated\n  HostName box.example\n', "Host box\n  Port abc\n", "Host box\n  ServerAliveInterval no\n"):
        with pytest.raises(LdsError) as e:
            parse_ssh_config(bad_ssh)
        assert e.value.code == "bad_ssh_config" and e.value.status == 422
