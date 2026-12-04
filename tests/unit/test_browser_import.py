"""Browser import keeps explicitly selected portable data in a new profile."""

import json

import pytest

BOOKMARKS = {
    "version": 1,
    "sync_metadata": "source-account",
    "roots": {
        "bookmark_bar": {
            "name": "Bar",
            "type": "folder",
            "children": [
                {
                    "name": "Docs folder",
                    "type": "folder",
                    "children": [{"type": "url", "name": "Docs", "url": "https://example.test/docs"}],
                },
                {"type": "url", "name": "Local file", "url": "file:///home/user/private"},
            ],
        },
    },
}
PREFERENCES = {
    "intl": {"accept_languages": "fr-CA,fr,en-US,fr"},
    "session": {"restore_on_startup": 4, "startup_urls": ["https://example.test/start", "file:///home/user/private"]},
    "extensions": {"settings": {"source": {"state": 1}}},
    "profile": {"cookie_controls_mode": 0},
}


@pytest.mark.parametrize("source", ["chrome", "edge", "brave"])
async def test_import_portable_files_into_a_fresh_profile(api, container, source):
    r = await api.post(
        "/imports/browser",
        data={"name": "Imported " + source, "source": source},
        files={
            "bookmarks": ("Bookmarks", json.dumps(BOOKMARKS)),
            "preferences": ("Preferences", json.dumps(PREFERENCES)),
        },
    )
    assert r.status_code == 201, r.text
    receipt = r.json()
    assert receipt == {
        "profile_id": receipt["profile_id"],
        "bookmarks": 1,
        "skipped_bookmarks": 1,
        "languages": 3,
        "start_urls": 1,
    }
    profile = (await api.get("/profiles/" + receipt["profile_id"])).json()
    assert profile["environment"]["languages"] == ["fr-CA", "fr", "en-US"]
    assert profile["start_urls"] == ["https://example.test/start"]
    assert profile["storage"]["third_party_cookies"] == "block"
    assert profile["automation"]["cdp_enabled"] is False
    data = container.profiles.paths(profile["id"]).user_data / "Default"
    assert {p.name for p in data.iterdir()} == {"Bookmarks"}
    saved = json.loads((data / "Bookmarks").read_text())
    children = saved["roots"]["bookmark_bar"]["children"]
    assert len(children) == 1 and children[0]["children"][0]["url"] == "https://example.test/docs"
    assert "source-account" not in str(saved) and "file:///" not in str(saved)


async def test_invalid_import_creates_no_profile(api, container):
    r = await api.post(
        "/imports/browser",
        data={"name": "Invalid", "source": "chrome"},
        files={"bookmarks": ("Bookmarks", b'{"version": 1, "roots": {"bookmark_bar": {"type": "url"}}}')},
    )
    assert r.status_code == 422 and r.json()["code"] == "browser_import_format"
    assert (await api.get("/profiles")).json()["items"] == []
    assert list(container.settings.profiles_dir.iterdir()) == []


async def test_a_browser_import_requires_full_access(api, container):
    token, _ = await container.auth.create_token("agent", "automation")
    r = await api.post(
        "/imports/browser",
        data={"name": "Invalid", "source": "chrome"},
        files={"preferences": ("Preferences", b"{}")},
        headers={"Authorization": "Bearer " + token},
    )
    assert r.status_code == 403 and r.json()["code"] == "token_scope"
