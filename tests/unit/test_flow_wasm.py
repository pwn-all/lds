"""Run the WASI sandbox against the flow worktree's fixtures."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from lds.automation import wasm
from lds.core.errors import LdsError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "automation"


@pytest.fixture
def module():
    wasmtime = pytest.importorskip("wasmtime")

    def compile_named(name):
        return wasm.compile_module(bytes(wasmtime.wat2wasm((FIXTURES / f"{name}.wat").read_text())))

    return compile_named


def test_wasm_has_no_preopened_files_or_custom_host_imports(module):
    assert json.loads(wasm.run_module(module("file"), b"{}")) == {"result": "denied"}
    with pytest.raises(LdsError) as error:
        module("env")
    assert error.value.code == "wasm_imports"


@pytest.mark.parametrize(
    ("fixture_name", "code"),
    [
        ("spin", "wasm_fuel"),
        ("grow", "wasm_memory"),
        ("flood", "wasm_output"),
    ],
)
def test_wasm_resource_limits(module, monkeypatch, fixture_name, code):
    monkeypatch.setattr(wasm, "LIMITS", replace(wasm.LIMITS, fuel=5_000_000))
    with pytest.raises(LdsError) as error:
        wasm.run_module(module(fixture_name), b"{}")
    assert error.value.code == code


def test_wasm_wall_clock_limit(module, monkeypatch):
    monkeypatch.setattr(wasm, "LIMITS", replace(wasm.LIMITS, fuel=10**12, timeout_s=0.2))
    with pytest.raises(LdsError) as error:
        wasm.run_module(module("spin"), b"{}")
    assert error.value.code == "wasm_timeout"
