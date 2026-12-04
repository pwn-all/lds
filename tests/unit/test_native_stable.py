"""native/stable.py: a build is of the current stable release, its pins from two sources."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("lds_stable", REPO / "native/stable.py")
st = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(st)

LISTING = "webkitgtk-2.52.6.tar.xz webkitgtk-2.53.92.tar.xz webkitgtk-2.54.2.tar.xz webkitgtk-2.54.3.tar.xz"
ORIG, DEB = "a" * 64, "b" * 64
DSC = f"Checksums-Sha256:\n {ORIG} 5 webkit2gtk_2.54.2.orig.tar.xz\n {DEB} 6 webkit2gtk_2.54.2-2.debian.tar.xz\n"


def pages(debian_versions, sums=ORIG):
    answers = {
        st.RELEASES: LISTING,
        st.DEBIAN_VERSIONS: json.dumps({"versions": [{"version": v} for v in debian_versions]}),
        st.DEBIAN_POOL + "webkit2gtk_2.54.2-2.dsc": DSC,
        st.RELEASES + "webkitgtk-2.54.2.tar.xz.sums": f"   sha256sum: {sums}\n",
    }
    return lambda url: answers[url]


def test_the_newest_stable_release_debian_packaged_is_the_one_to_build(monkeypatch, capsys):
    monkeypatch.setattr(st.ab, "fetch", pages(["2.54.2-1", "2.54.2-2", "2.54.2-1~bpo13+1", "2.52.6-1"]))
    assert st.webkitgtk("2.52.6") == {
        "WEBKITGTK_VERSION": "2.54.2",  # 2.53.92 is a development snapshot; Debian has no 2.54.3 yet
        "DEBIAN_VERSION": "2.54.2-2",
        "ORIG_SHA256": ORIG,
        "DEBIAN_SHA256": DEB,
    }
    assert "WebKitGTK 2.54.3 is out, Debian has packaged up to 2.54.2" in capsys.readouterr().err
    assert st.webkitgtk("2.54.2") == {}


def test_a_tarball_whose_two_hashes_differ_is_refused(monkeypatch):
    monkeypatch.setattr(st.ab, "fetch", pages(["2.54.2-2"], sums="c" * 64))
    with pytest.raises(ValueError, match=r"not webkitgtk\.org's"):
        st.webkitgtk("2.52.6")


def test_an_unreadable_source_stops_the_build(monkeypatch, capsys):
    def down(_url):
        raise OSError("down")

    monkeypatch.setattr(st.ab, "fetch", down)
    assert st.main(["webkitgtk", "2.52.6"]) == 1
    assert "cannot read the current webkitgtk stable" in capsys.readouterr().err
    monkeypatch.setattr(st.ab, "fetch", pages(["2.54.2-2"]))
    assert st.main(["webkitgtk", "2.54.2"]) == 0
    assert capsys.readouterr().out == ""  # current: build.sh keeps its pin
