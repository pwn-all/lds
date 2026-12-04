import pytest
from pydantic import ValidationError

from lds.core.errors import Conflict
from lds.core.states import check_transition
from lds.schemas.environment import BrowserEnvironmentConfig, resolve_for_build
from lds.schemas.network import NetworkBody
from lds.schemas.profile import ProfileCreate


def test_restart_after_crash_and_error_is_allowed():
    for state in ("STOPPED", "ERROR", "CRASHED", "CREATED"):
        check_transition(state, "VALIDATING")
    with pytest.raises(Conflict):
        check_transition("RUNNING", "STARTING")
    with pytest.raises(Conflict):
        check_transition("IMPORT_FAILED", "VALIDATING")


@pytest.mark.parametrize("bad", [{"timezone": "Mars/Base"}, {"timezone": "../../etc"}, {"languages": ["en US"]},
                                 {"device_memory": 3}, {"color_depth": 7}, {"user_agent": "a\nb"},
                                 {"device_scale_factor": 9}, {"unknown_field": 1}])
def test_environment_rejects_invalid(bad):
    with pytest.raises(ValidationError):
        BrowserEnvironmentConfig.model_validate(bad)


def test_environment_defaults_and_version_placeholders():
    env = BrowserEnvironmentConfig.model_validate({
        "user_agent": "X Chrome/{major}.0.0.0", "timezone": "Europe/Berlin",
        "client_hints": {"brands": [{"brand": "Chromium", "version": "{major}"}],
                         "full_version_list": [{"brand": "Chromium", "version": "{full}"}]}})
    assert env.locale == "en-US"
    resolved = resolve_for_build(env, "141.0.7390.37")
    assert resolved.user_agent == "X Chrome/141.0.0.0"
    assert resolved.client_hints.brands[0].version == "141"
    assert resolved.client_hints.full_version_list[0].version == "141.0.7390.37"


def test_profile_validation():
    with pytest.raises(ValidationError):
        ProfileCreate(name="x", start_urls=["file:///etc/passwd"])
    with pytest.raises(ValidationError):
        ProfileCreate(name="x", permissions={"camera": "granted", "bogus": "granted"})
    p = ProfileCreate(name="x", start_urls=["https://example.org/", "about:blank"], permissions={"camera": "denied"})
    assert p.isolation == "process"


def test_network_sections_must_match_kind():
    with pytest.raises(ValidationError):
        NetworkBody(name="n", kind="socks5")
    with pytest.raises(ValidationError):
        NetworkBody(name="n", kind="direct", proxy={"host": "127.0.0.1", "port": 1080})
    with pytest.raises(ValidationError):
        NetworkBody(name="n", kind="socks5", proxy={"host": "bad host!", "port": 1080})
    ok = NetworkBody(name="n", kind="socks5", proxy={"host": "proxy.example", "port": 1080})
    assert ok.kill_switch is True


def test_committed_json_schemas_match_the_models():
    import json
    from pathlib import Path

    from lds.schemas.export import DEFAULT_DIR, schemas

    root = Path(__file__).resolve().parents[2] / "config" / "schemas"
    assert root == DEFAULT_DIR  # from any working directory: no second copy (backend/config/schemas) can drift
    assert not (root.parents[1] / "backend" / "config").exists()
    for name, schema in schemas().items():
        assert json.loads((root / name).read_text()) == json.loads(json.dumps(schema)), (
            f"{name} is stale: run python -m lds.schemas.export")
