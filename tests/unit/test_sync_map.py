"""Synchronized windows (lds.services.sync) without browsers: what is mirrored, the proportional mapping, anchors,
refusals and the fan-out to followers' runtime input streams."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from lds.core.errors import LdsError
from lds.core.events import EventBus
from lds.runtime.browser.screencast import scale_points
from lds.services import sync


@pytest.mark.parametrize(
    ("msg", "want"),
    [
        ({"type": "mouse", "event": "mousePressed"}, True),
        ({"type": "wheel"}, True),
        ({"type": "key", "event": "keyDown"}, True),
        ({"type": "touch", "event": "touchStart"}, True),
        ({"type": "navigate", "url": "https://example.org/"}, True),
        ({"type": "reload"}, True),
        ({"type": "record", "on": True}, False),
        ({"type": "pick", "x": 1, "y": 1}, False),
        ({"type": "share"}, False),
        ("mouse", False),
    ],
)
def test_only_input_navigate_and_reload_are_mirrored(msg, want):
    assert sync.mirrored(msg) is want


def test_presses_and_releases_carry_an_anchor_moves_do_not():
    assert sync.anchored({"type": "mouse", "event": "mousePressed"})
    assert sync.anchored({"type": "touch", "event": "touchEnd"})
    assert not sync.anchored({"type": "mouse", "event": "mouseMoved"})
    assert not sync.anchored({"type": "key", "event": "keyDown"})


def test_a_leaders_point_is_proportional_on_a_bigger_follower():
    leader, follower = (1280, 800), (1920, 1080)
    sx, sy = follower[0] / leader[0], follower[1] / leader[1]
    assert scale_points({"type": "mouse", "x": 640, "y": 400}, sx, sy) == {"type": "mouse", "x": 960, "y": 540}


def test_a_follower_is_refused_with_its_reason():
    g = sync.Group("L")
    assert sync.refusal(g, "L", "chromium", "RUNNING", None) == "the leader itself"
    assert sync.refusal(g, "A", "android_avd", "RUNNING", None) == sync.NO_WEBKIT
    assert "WebKit" in sync.NO_WEBKIT
    assert sync.refusal(g, "A", "chromium", "STOPPED", None) == "not running (STOPPED)"
    assert sync.refusal(g, "A", "chromium", "RUNNING", "M") == "already in another group"
    g.followers = {str(i): sync.Follower(str(i), "f") for i in range(sync.MAX_FOLLOWERS)}
    assert "at most" in sync.refusal(g, "A", "chromium", "RUNNING", None)
    assert sync.refusal(sync.Group("L"), "A", "chromium", "RUNNING", None) is None


class Profiles:
    def __init__(self, **rows):
        self.rows = rows

    async def get(self, pid):
        if pid not in self.rows:
            raise LdsError("not_found", "no", status=404)
        status, runtime = self.rows[pid]
        return SimpleNamespace(id=pid, name=f"p-{pid}", status=status, runtime=runtime)


class Container:  # weak-referenceable, as the real one (sync.of keys on it)
    def __init__(self, **rows):
        self.profiles, self.bus = Profiles(**rows), EventBus()
        self.extras = {}
        self.browsers = SimpleNamespace(socket_path=lambda pid: f"/sock/{pid}")


def container(**rows):
    return Container(**rows)


async def test_a_group_ends_when_its_leader_stops_and_a_stopped_follower_leaves_with_the_reason():
    c = container(L=("RUNNING", "chromium"), A=("RUNNING", "chromium"), B=("RUNNING", "chromium"),
                  W=("RUNNING", "android_avd"), S=("STOPPED", "chromium"))  # fmt: skip
    s = sync.of(c)
    got = await s.set("L", ["A", "B", "W", "S", "nope", "A"])
    assert [f["id"] for f in got["followers"]] == ["A", "B"]
    assert {r["id"]: r["reason"] for r in got["refused"]} == {"W": sync.NO_WEBKIT, "S": "not running (STOPPED)",
                                                              "nope": "no such profile"}  # fmt: skip
    with pytest.raises(LdsError, match="follows another"):
        await s.set("A", ["B"])
    await asyncio.sleep(0)
    c.bus.publish("profile.status", id="B", status="STOPPING", previous="RUNNING")
    await asyncio.sleep(0.01)
    b = next(f for f in s.status("L")["followers"] if f["id"] == "B")
    assert b["state"] == "left" and "STOPPING" in b["last_error"]
    c.bus.publish("profile.status", id="L", status="STOPPED", previous="STOPPING")
    await asyncio.sleep(0.01)
    assert s.status("L") == {"leader": None, "target_id": None, "followers": [], "refused": []}
    await sync.close(c)


class Stream:
    def __init__(self, answers):
        self.reader = asyncio.StreamReader()
        for a in answers:
            self.reader.feed_data(json.dumps(a).encode() + b"\n")
        self.lines = []
        self.closed = False

    def write(self, data):
        self.lines.append(json.loads(data))

    async def drain(self):
        pass

    def close(self):
        self.closed = True


async def test_the_fanout_sends_followers_the_leaders_input_with_viewport_and_anchor(monkeypatch):
    c = container(L=("RUNNING", "chromium"), A=("RUNNING", "chromium"))
    s = sync.of(c)
    await s.set("L", ["A"])
    streams, calls = {}, []

    async def open_stream(path, name, params=None, timeout=10):
        assert name == "input"
        streams[path] = Stream([{"type": "anchored"}, {"type": "unanchored"}])
        return streams[path].reader, streams[path]

    async def call(path, method, params=None, timeout=10):
        calls.append((path, method, params))
        return {"path": "#b", "fx": 0.5, "fy": 0.25}

    monkeypatch.setattr(sync.control, "open_stream", open_stream)
    monkeypatch.setattr(sync.control, "call", call)
    fan = sync.Fanout(c, "L", "T1")
    fan.down(b'{"type": "viewport", "width": 1280, "height": 800}\n')
    fan.down(b'{"type": "frame", "data": "..."}\n')
    await fan.send(json.dumps({"type": "record", "on": True}))  # not mirrored
    await fan.send(json.dumps({"type": "mouse", "event": "mouseMoved", "x": 1, "y": 2}))
    await fan.send(json.dumps({"type": "mouse", "event": "mousePressed", "x": 10, "y": 20}))
    lines = streams["/sock/A"].lines
    assert [m["type"] for m in lines] == ["mouse", "mouse"]
    assert lines[0]["vp"] == [1280, 800] and "anchor" not in lines[0]
    assert lines[1]["anchor"] == {"path": "#b", "fx": 0.5, "fy": 0.25}
    assert calls == [("/sock/L", "input.anchor", {"x": 10.0, "y": 20.0, "target_id": "T1"})]
    await asyncio.sleep(0.01)
    a = s.status("L")["followers"][0]
    assert (a["anchored"], a["unanchored"]) == (1, 1)
    s.end("L")
    await fan.send(
        json.dumps({"type": "mouse", "event": "mouseMoved", "x": 1, "y": 2})
    )  # the group ended: streams closed
    assert streams["/sock/A"].closed and len(lines) == 2
    await sync.close(c)


async def test_put_fans_out_in_order_on_its_own_task_without_holding_the_leader(monkeypatch):
    """A slow anchor (up to 5 s) or follower delays the followers only: put() returns at once."""
    c = container(L=("RUNNING", "chromium"), A=("RUNNING", "chromium"))
    await sync.of(c).set("L", ["A"])
    release, streams = asyncio.Event(), {}

    async def open_stream(path, name, params=None, timeout=10):
        streams[path] = Stream([])
        return streams[path].reader, streams[path]

    async def call(path, method, params=None, timeout=10):
        await release.wait()
        return {"path": "#b", "fx": 0.5, "fy": 0.5}

    monkeypatch.setattr(sync.control, "open_stream", open_stream)
    monkeypatch.setattr(sync.control, "call", call)
    fan = sync.Fanout(c, "L", "T1")
    try:
        fan.put(json.dumps({"type": "mouse", "event": "mousePressed", "x": 1, "y": 1}))
        fan.put(json.dumps({"type": "mouse", "event": "mouseReleased", "x": 1, "y": 1}))
        await asyncio.sleep(0.01)
        assert "/sock/A" not in streams  # the press waits for its anchor; the leader's loop went on
        release.set()
        for _ in range(50):
            if len(streams.get("/sock/A", Stream([])).lines) == 2:
                break
            await asyncio.sleep(0.01)
        assert [m["event"] for m in streams["/sock/A"].lines] == ["mousePressed", "mouseReleased"]
    finally:
        await fan.close()
        await sync.close(c)
    assert fan.task is not None and fan.task.cancelled()
