"""LDS as the default browser (lds.desktop, lds.api.open): registered only on `lds default-browser enable`,
undone by `disable`; a link opens in the profile set for links or waits for the person's choice in the UI."""

import shutil
import subprocess
import sys

import pytest

from lds import desktop
from lds.api import open as links
from lds.cli.main import build_parser


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A desktop of its own: HOME and the XDG directories in tmp_path, a handler the person already had."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION"):
        monkeypatch.delenv(var, raising=False)
    cfg = tmp_path / "home" / ".config"
    cfg.mkdir(parents=True)
    apps = tmp_path / "home" / ".local" / "share" / "applications"
    apps.mkdir(parents=True)  # xdg-mime answers a handler only when its desktop file lists the type
    (apps / "firefox.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\nMimeType=x-scheme-handler/http;\n"
    )
    (cfg / "mimeapps.list").write_text("[Default Applications]\nx-scheme-handler/http=firefox.desktop\n"
                                       "image/png=eog.desktop\n")  # fmt: skip
    return tmp_path / "home"


def query(mime: str) -> str:
    return subprocess.run(["xdg-mime", "query", "default", mime], capture_output=True, text=True).stdout.strip()


def test_the_exec_line_quotes_as_the_desktop_spec_says():
    assert desktop.quote("/usr/bin/lds") == "/usr/bin/lds"
    assert desktop.quote("/home/a b/lds") == '"/home/a b/lds"'
    assert desktop.quote('x"$`\\') == '"x\\"\\$\\`\\\\"' and desktop.quote("50%") == "50%%"
    entry = desktop.desktop_entry(["/opt/lds/bin/lds", "--data-dir", "/home/a b/.lds", "--port", "8765"])
    assert 'Exec=/opt/lds/bin/lds --data-dir "/home/a b/.lds" --port 8765 open %u\n' in entry
    assert "MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;\n" in entry


@pytest.mark.skipif(not shutil.which("xdg-mime"), reason="xdg-utils is not installed")
def test_enable_registers_and_disable_restores(home, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert desktop.status()["enabled"] is False and query("x-scheme-handler/http") == "firefox.desktop"
    lds = [sys.executable, "-m", "lds.cli.main", "--data-dir", str(data)]  # xdg-mime skips an Exec that is missing
    state = desktop.enable(data, lds)
    assert state["enabled"] is True and state["default_web_browser"] is True
    for mime in desktop.MIME_TYPES:
        assert query(mime) == desktop.DESKTOP_FILE
    entry = (home / ".local" / "share" / "applications" / desktop.DESKTOP_FILE).read_text()
    assert f"Exec={sys.executable} -m lds.cli.main --data-dir {data} open %u" in entry
    desktop.enable(data, lds)  # twice: the record of the person's handlers is kept
    state = desktop.disable(data)
    assert (
        state["enabled"] is False and not (home / ".local" / "share" / "applications" / desktop.DESKTOP_FILE).exists()
    )
    text = (home / ".config" / "mimeapps.list").read_text()
    assert "x-scheme-handler/http=firefox.desktop" in text and "image/png=eog.desktop" in text
    assert desktop.DESKTOP_FILE not in text and not (data / desktop.STATE_FILE).exists()


def test_the_cli_has_the_commands():
    ap = build_parser()
    assert ap.parse_args(["open", "https://example.com/"]).url == "https://example.com/"
    assert ap.parse_args(["default-browser", "enable"]).action == "enable"
    with pytest.raises(SystemExit):
        ap.parse_args(["default-browser", "on"])


async def test_without_a_profile_for_links_the_ui_chooses(api, container):
    q = container.bus.subscribe()
    r = await api.post("/open", json={"url": "https://example.com/a?b=1"})
    assert r.status_code == 200 and r.json()["status"] == "choose"
    rid = r.json()["request_id"]
    event = q.get_nowait()
    assert event == {**event, "type": "links.choose", "request_id": rid} and "url" not in event  # not on the stream
    assert (await api.get(f"/open/pending/{rid}")).json() == {"request_id": rid, "url": "https://example.com/a?b=1"}
    for url in ("file:///tmp/test.html", "https://", "http://example.com:invalid"):
        assert (await api.post("/open", json={"url": url})).status_code == 422
    assert (await api.put("/open/settings", json={"default_profile_id": "nope"})).status_code == 404
    invalid = {"profile_id": "nope", "request_id": rid, "url": "https://example.test/wrong"}
    assert (await api.post("/open", json=invalid)).json()["code"] == "link_changed"
    invalid["url"] = "https://example.com/a?b=1"
    assert (await api.post("/open", json=invalid)).status_code == 404
    assert (await api.get(f"/open/pending/{rid}")).status_code == 200


async def test_a_link_opens_in_the_profile_for_links_started_if_needed(api, container, monkeypatch):
    p = (await api.post("/profiles", json={"name": "links"})).json()
    assert (await api.put("/open/settings", json={"default_profile_id": p["id"]})).json() == {
        "default_profile_id": p["id"]
    }
    started, opened = [], []

    async def start(pid, actor, wait=False, password=None):
        started.append((pid, actor, wait))
        await container.profiles.set_status(pid, "RUNNING", force=True)
        return await container.profiles.get(pid)

    async def call(sock, method, params=None, timeout=10):
        opened.append((method, params))
        return {"target_id": "T9"}

    monkeypatch.setattr(container.browsers, "request_start", start)
    monkeypatch.setattr(links.control, "call", call)
    r = await api.post("/open", json={"url": "https://example.com/x"})
    assert r.json() == {"status": "opened", "profile_id": p["id"], "target_id": "T9"}
    assert started == [(p["id"], "token:cli (local file)", True)] and opened == [
        ("open_url", {"url": "https://example.com/x"})
    ]
    row = next(e for e in (await api.get("/events")).json() if e["action"] == "links.open")
    assert row["details"] == {"host": "example.com"}  # not the whole URL
    await api.post("/open", json={"url": "https://example.com/y"})
    assert len(started) == 1  # running now: opened without a start

    await api.put("/open/settings", json={"default_profile_id": None})
    pending = {"url": "https://example.com/once"}
    rid = (await api.post("/open", json=pending)).json()["request_id"]
    choice = {**pending, "request_id": rid, "profile_id": p["id"]}
    assert (await api.post("/open", json=choice)).json()["status"] == "opened"
    assert (await api.post("/open", json=choice)).status_code == 404
    assert (await api.get(f"/open/pending/{rid}")).status_code == 404
