"""Natural input (lds.runtime.input.natural_events): the motor profile per device class, timing, ordering and the sink's
real waits."""

import asyncio
import itertools
import statistics
from types import SimpleNamespace

import pytest

from lds.core.errors import LdsError
from lds.runtime import input as I
from lds.schemas.environment import BrowserEnvironmentConfig as Env

WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0"
PHONE = {"mobile": True, "touch": True, "screen": {"width": 412, "height": 915}}
PROSE = "the quick brown fox jumps over the lazy dog and then it runs far away into the woods to rest a while"


def motor(cls="pc", seed="1" * 32, **env):
    e = Env(noise_seed=seed, **({"user_agent": WIN} if cls == "pc" else {"user_agent": MAC} if cls == "mac" else env))
    assert I.device_class(e) == cls
    return I.motor_profile(e)


def ats(events, kind):
    return [e["at"] for e in events if e["type"] == kind]


def test_device_classes_and_their_ranges():
    tablet = Env(noise_seed="2" * 32, user_agent="Mozilla/5.0 (Linux; Android 10; K)", touch=True,
                 screen={"width": 1280, "height": 800})  # fmt: skip
    assert I.device_class(tablet) == "tablet" and I.device_class(Env(**PHONE)) == "phone"
    assert I.device_class(Env()) == "pc" and I.device_class(Env(user_agent=MAC)) == "mac"
    assert motor("pc").notch == 100 and I.motor_profile(Env()).notch == 120  # Windows, else this host's X server
    for seed in ("0" * 32, "a" * 32, "f" * 32):
        for cls, extra in (("pc", {}), ("mac", {}), ("phone", PHONE)):
            m = motor(cls, seed, **extra)
            for k, (lo, hi) in I.MOTOR_RANGES[cls].items():
                assert lo <= getattr(m, k) <= hi, (cls, k)
    assert motor("pc", "a" * 32) == motor("pc", "a" * 32) != motor("pc", "b" * 32)  # stable per profile
    fast = I.motor_profile(Env(noise_seed="1" * 32, user_agent=WIN), speed=2)
    assert fast.wpm == 2 * motor().wpm and fast.fitts_b == motor().fitts_b / 2


def test_deterministic_per_seed_and_action_varying_across_calls():
    m, acts = motor(), [{"do": "click", "x": 300.5, "y": 200.25, "w": 40}, {"do": "type", "text": "Hi there"}]
    one = I.natural_events(acts, "pc", m, start=(10, 10), nonce=1)
    assert one == I.natural_events(acts, "pc", m, start=(10, 10), nonce=1)
    assert one != I.natural_events(acts, "pc", m, start=(10, 10), nonce=2)
    assert one != I.natural_events(acts, "pc", motor(seed="9" * 32), start=(10, 10), nonce=1)


def test_a_click_glides_to_the_exact_point_then_presses_and_releases():
    m = motor()
    ev = I.natural_events([{"do": "click", "x": 300.5, "y": 200.25, "w": 40, "count": 2}], "pc", m, start=(900, 600))
    assert ev == sorted(ev, key=lambda e: e["at"])
    moves = [e for e in ev if e["type"] == "mouseMoved"]
    assert len(moves) > 20 and (moves[-1]["x"], moves[-1]["y"]) == (300.5, 200.25)  # endpoint exact
    assert all(float(e["x"]).is_integer() for e in moves[:-1])  # a mouse moves in whole pixels
    gaps = [b["at"] - a["at"] for a, b in itertools.pairwise(moves)]
    assert min(gaps) >= 1 / 125 - 1e-3  # the mouse's report rate
    presses = [e for e in ev if e["type"] in {"mousePressed", "mouseReleased"}]
    assert [(e["type"], e["clickCount"]) for e in presses] == [
        ("mousePressed", 1), ("mouseReleased", 1), ("mousePressed", 2), ("mouseReleased", 2)]  # fmt: skip
    assert all((e["x"], e["y"]) == (300.5, 200.25) for e in presses)
    hold, gap = presses[1]["at"] - presses[0]["at"], presses[2]["at"] - presses[1]["at"]
    assert 0.03 <= hold <= 0.3 and 0.04 <= gap <= 0.3  # a double click within the OS's 500 ms
    assert presses[0]["at"] - moves[-1]["at"] >= 0.05  # it rests on the target before pressing (hover menus open)
    right = I.natural_events([{"do": "click", "x": 5, "y": 5, "button": "right"}], "pc", m, start=(5, 5))
    assert [(e["type"], e["buttons"]) for e in right] == [("mousePressed", 2), ("mouseReleased", 0)]


def test_fitts_time_grows_with_distance_and_with_smaller_targets():
    m = motor()

    def press_at(d, w):
        return statistics.mean(
            ats(I.natural_events([{"do": "click", "x": 50 + d, "y": 50, "w": w}], "pc", m, start=(50, 50), nonce=n),
                "mousePressed")[0]
            for n in range(30)
        )  # fmt: skip

    assert press_at(100, 40) < press_at(400, 40) < press_at(1200, 40)
    assert press_at(400, 80) < press_at(400, 20) < press_at(400, 6)
    small = I.natural_events([{"do": "click", "x": 650, "y": 50, "w": 8}], "pc", m, start=(50, 50))
    big = I.natural_events([{"do": "click", "x": 650, "y": 50, "w": 200}], "pc", m, start=(50, 50))
    pause = max(b["at"] - a["at"] for a, b in itertools.pairwise(small) if b["type"] == "mouseMoved")
    assert pause > max(b["at"] - a["at"] for a, b in itertools.pairwise(big) if b["type"] == "mouseMoved")
    # the correction near a small target: a pause between two submovements


def test_typing_takes_about_the_profile_s_speed_with_its_order():
    for cls, extra in (("pc", {}), ("mac", {}), ("phone", PHONE)):
        m = motor(cls, **extra)
        ev = I.natural_events([{"do": "type", "text": PROSE}], cls, m, touch=cls == "phone")
        expected = len(PROSE) * 60 / (m.wpm * 5)
        assert 0.75 * expected < ev[-1]["at"] < 1.3 * expected, (cls, ev[-1]["at"], expected)
        assert "".join(e["text"] for e in ev if e["type"] == "keyDown" and "text" in e) == PROSE
    ev = I.natural_events([{"do": "type", "text": "Hello. All good"}], "pc", motor())
    down: set[str] = set()
    for e in ev:  # every key goes down and up once at a time ("ll"), Shift around the capitals only
        if e["type"] == "keyDown":
            assert e["code"] not in down
            down.add(e["code"])
        elif e["type"] == "keyUp":
            down.remove(e["code"])
    keys = [(e["type"], e["key"]) for e in ev]
    for cap in ("H", "A"):
        i = keys.index(("keyDown", cap))
        assert keys[i - 1] == ("keyDown", "Shift") and ("keyUp", "Shift") in keys[i + 1 : i + 3]
        assert next(e for e in ev if e["key"] == cap)["modifiers"] == 8
    assert next(e for e in ev if e["key"] == "Shift" and e["type"] == "keyDown")["code"] == "ShiftLeft"  # H: right hand
    assert [e["code"] for e in ev if e["key"] == "Shift"][2:] == ["ShiftRight", "ShiftRight"]  # A: left hand
    t = [e["at"] for e in ev if e["type"] == "keyDown" and e["key"] != "Shift"]  # one per character
    assert t[7] - t[6] > statistics.median(b - a for a, b in itertools.pairwise(t[:5]))  # a new sentence's pause
    phone = I.natural_events([{"do": "type", "text": "Hi"}], "phone", motor("phone", **PHONE), touch=True)
    assert [e["key"] for e in phone] == ["H", "H", "i", "i"]  # a soft keyboard: no Shift key events


def test_the_profile_s_layout_gives_the_codes():
    german = {"KeyY": "z", "KeyZ": "y", "Semicolon": "ö"}
    ev = I.natural_events([{"do": "type", "text": "zyÖ"}], "pc", motor(), layout=german)
    assert [e["code"] for e in ev if e["type"] == "keyDown" and e["key"] != "Shift"] == ["KeyY", "KeyZ", "Semicolon"]
    assert next(e for e in ev if e["key"] == "z")["windowsVirtualKeyCode"] == ord("Z")
    azerty, up = {"Digit1": "&", "KeyQ": "a"}, {"Digit1": "1", "KeyQ": "A"}  # AZERTY: digits with Shift
    ev = I.natural_events([{"do": "type", "text": "1&A"}], "pc", motor(), layout=azerty, shifted=up)
    keys = [(e["code"], e["modifiers"]) for e in ev if e["type"] == "keyDown" and e["key"] != "Shift"]
    assert keys == [("Digit1", 8), ("Digit1", 0), ("KeyQ", 8)]


def test_a_shortcut_holds_its_modifiers_around_the_key():
    ev = I.natural_events([{"do": "key", "key": "Control+a"}], "pc", motor())
    assert [(e["type"], e["key"], e["modifiers"]) for e in ev] == [
        ("keyDown", "Control", 2), ("keyDown", "a", 2), ("keyUp", "a", 2), ("keyUp", "Control", 0)]  # fmt: skip
    assert "text" not in ev[1] and ev[0]["at"] < ev[1]["at"] < ev[2]["at"] < ev[3]["at"]


def test_scrolls_per_class():
    win = I.natural_events([{"do": "scroll", "x": 400, "y": 300, "dy": 730}], "pc", motor(), start=(400, 300))
    assert [e["deltaY"] for e in win if e["type"] == "mouseWheel"] == [100.0] * 7  # whole notches of Windows
    mac = I.natural_events([{"do": "scroll", "x": 400, "y": 300, "dy": -1500}], "mac", motor("mac"), start=(400, 300))
    deltas = [e["deltaY"] for e in mac if e["type"] == "mouseWheel"]
    assert len(deltas) > 30 and sum(deltas) == pytest.approx(-1500) and any(not float(d).is_integer() for d in deltas)
    assert abs(deltas[-1]) < max(map(abs, deltas)) / 4  # the momentum's tail
    phone = I.natural_events([{"do": "scroll", "x": 200, "y": 400, "dy": 700}], "phone", motor("phone", **PHONE),
                             touch=True)  # fmt: skip
    presses = [e for e in phone if e["type"] == "mousePressed"]
    releases = [e for e in phone if e["type"] == "mouseReleased"]
    assert len(presses) == 3 and sum(p["y"] - r["y"] for p, r in zip(presses, releases, strict=True)) == 700
    last_move = [e for e in phone if e["type"] == "mouseMoved"][-1]
    assert releases[-1]["at"] - last_move["at"] >= 0.06  # the finger rests: no fling


def test_a_phone_taps_without_hover_and_a_swipe_flings():
    m = motor("phone", **PHONE)
    tap = I.natural_events([{"do": "tap", "x": 100, "y": 500}], "phone", m, touch=True, start=(300, 200))
    assert [e["type"] for e in tap] == ["mousePressed", "mouseReleased"]
    assert tap[0]["at"] > 0.08 and 0.03 <= tap[1]["at"] - tap[0]["at"] <= 0.3  # the finger's travel, its hold
    swipe = I.natural_events([{"do": "swipe", "x": 200, "y": 700, "to": [200, 100]}], "phone", m, touch=True)
    moves = [e for e in swipe if e["type"] == "mouseMoved"]
    assert (moves[-1]["x"], moves[-1]["y"]) == (200, 100) and swipe[-1]["type"] == "mouseReleased"
    last = (moves[-2]["y"] - moves[-1]["y"]) / (moves[-1]["at"] - moves[-2]["at"])
    assert last > 1000  # px/s when the finger lifts: a fling


def test_instant_is_unchanged():
    ev = I.plain_events([{"do": "dblclick", "x": 1, "y": 2}, {"do": "type", "text": "A"}], touch=False)
    assert {e["at"] for e in ev} == {0} and [e["type"] for e in ev] == [
        "mouseMoved", "mousePressed", "mouseReleased", "mousePressed", "mouseReleased", "keyDown", "keyUp"]  # fmt: skip
    assert ev[-1]["modifiers"] == 8


class Cdp:
    def __init__(self):
        self.sent = []

    async def send(self, method, params, session=None, timeout=None):
        if method == "Runtime.evaluate":  # the wait for the page's first paint, in LDS's isolated world
            self.sent.append((asyncio.get_running_loop().time(), "paint", params))
            return {"result": {"value": 1}}
        if not method.startswith("Input."):
            return {"frameTree": {"frame": {"id": "F1", "loaderId": "L1"}}, "executionContextId": 7}
        self.sent.append((asyncio.get_running_loop().time(), method, params))
        return {}


def host(**env):
    pages = SimpleNamespace(page_session=lambda _tid=None: ("T1", "S1"))
    return SimpleNamespace(env=Env(noise_seed="3" * 32, **env), spec=SimpleNamespace(input_speed=None),
                           supervisor=pages, cdp=Cdp())  # fmt: skip


async def test_the_sink_waits_for_each_event_s_time():
    h = host()
    t0 = asyncio.get_running_loop().time()
    events = [{"type": "mouseMoved", "at": at, "x": 1, "y": 1} for at in (0, 0.15, 0.3)]
    await I.CdpSink(h).play(None, events)
    assert [round(t - t0, 2) for t, _m, _p in h.cdp.sent] == pytest.approx([0, 0.15, 0.3], abs=0.03)
    played = await I.run_actions(h, None, [{"do": "key", "key": "Enter"}])
    assert played["input"] == "natural" and 30 <= played["duration_ms"] <= 300 and played["events"] == 2
    assert played["duration_ms"] / 1000 <= h.cdp.sent[-1][0] - h.cdp.sent[-2][0] + 0.03


async def test_presses_keys_and_scrolls_wait_for_the_first_paint_and_moves_do_not():
    """Chromium drops every input but mouse moves until the page's first frame, on every device class."""
    for action in ({"do": "click", "x": 5, "y": 5}, {"do": "key", "key": "a"}, {"do": "scroll", "x": 5, "y": 5, "dy": 99}):
        for mode in ("instant", "natural"):
            h = host()
            await I.run_actions(h, None, [action], mode)
            assert [m for _t, m, _p in h.cdp.sent].count("paint") == 1 and h.cdp.sent[0][1] == "paint", (action, mode)
            assert h.cdp.sent[0][2]["expression"] == I.FIRST_PAINT_JS
    h = host()
    await I.run_actions(h, None, [{"do": "move", "x": 10, "y": 10}])
    assert "paint" not in [m for _t, m, _p in h.cdp.sent]


async def test_a_natural_plan_too_long_for_one_call_is_refused_before_any_input():
    h = host()
    with pytest.raises(LdsError) as e:
        await I.run_actions(h, None, [{"do": "type", "text": PROSE * 6}])
    assert e.value.code == "input_too_long" and "instant" in e.value.hint and h.cdp.sent == []
    assert (await I.run_actions(h, None, [{"do": "type", "text": PROSE * 6}], "instant"))["duration_ms"] == 0
    natural = await I.run_actions(h, None, [{"do": "move", "x": 10, "y": 10}])
    assert h.pointer == (10, 10) and natural["events"] > 1  # the next movement starts there


async def test_a_flow_replayed_in_a_new_browser_run_takes_another_path():
    """The same profile's same input in two runs: its motor profile, not its path (a site comparing mouse telemetry
    across visits would see a replay); within one run each call differs too."""
    act = [{"do": "move", "x": 600, "y": 400}]

    async def moves(h):
        h.pointer = (100, 100)
        await I.run_actions(h, None, act)
        return [(p["x"], p["y"]) for _t, _m, p in h.cdp.sent]

    one, two = host(), host()
    first, second = await moves(one), await moves(two)
    assert first != second and first[-1] == second[-1] == (600, 400)
    assert I.motor_profile(one.env) == I.motor_profile(two.env)  # the same person
