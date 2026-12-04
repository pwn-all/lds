"""lds.platform.fontconfig: fc-query, fc-list and fc-match from the fontconfig library (Windows has only the library):
the same text as the tools, through their own formatter. Checked here against the tools themselves."""

import shutil
import subprocess
from pathlib import Path

import pytest

from lds.platform import fontconfig

LIB = Path("/usr/lib/x86_64-linux-gnu/libfontconfig.so.1")
pytestmark = pytest.mark.skipif(not (LIB.is_file() and shutil.which("fc-list")), reason="fontconfig and its tools")


def tool(*argv: str, env: dict | None = None) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=True, env=env).stdout


def test_the_library_answers_as_the_tools(tmp_path):
    fmt = "%{family[0]}|%{style[0]}|%{postscriptname}\n"
    font = tool("fc-match", "-f", "%{file}", "sans-serif")
    assert fontconfig.emulate(["fc-query", "-f", fmt, font], dll=LIB) == (0, tool("fc-query", "-f", fmt, font))
    assert fontconfig.emulate(["fc-query", "-f", fmt, str(tmp_path / "none.ttf")], dll=LIB) == (1, "")
    # a closed configuration of one directory: the same list and the same match as the tools under it
    conf = tmp_path / "fonts.conf"
    conf.write_text(f"<fontconfig><dir>{Path(font).parent}</dir><cachedir>{tmp_path}</cachedir></fontconfig>")
    env = {"FONTCONFIG_FILE": str(conf), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    listed = fontconfig.emulate(["fc-list", "--format", "%{family[0]}\n"], env, dll=LIB)[1]
    assert sorted(listed.splitlines()) == sorted(tool("fc-list", "--format", "%{family[0]}\n", env=env).splitlines())
    assert fontconfig.emulate(["fc-match", "-f", "%{family[0]}", "serif"], env, dll=LIB) == (
        0, tool("fc-match", "-f", "%{family[0]}", "serif", env=env))  # fmt: skip
