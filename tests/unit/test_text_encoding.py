"""Files the backend writes as text are UTF-8 on every OS: Windows' locale encoding (cp1252) cannot write a profile's
non-Latin-1 values (a city name in a launch spec ended a start with UnicodeEncodeError)."""

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend" / "lds"


def test_every_text_mode_fdopen_and_path_text_call_names_its_encoding():
    missing = []
    for path in BACKEND.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            name, kw = node.func.attr, {k.arg for k in node.keywords}
            if (
                name in ("read_text", "write_text")
                and "encoding" not in kw
                and len(node.args) < (2 if name == "write_text" else 1)
            ):
                missing.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
            mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "r"
            if name == "fdopen" and "b" not in str(mode) and "encoding" not in kw:
                missing.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
    assert not missing, missing
