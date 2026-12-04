"""The live view's recorder (lds.runtime.browser.recorder): live-view messages in, flow steps (the Step contract with
ai-flows) out; a password never kept."""

from lds.automation.tools import Step
from lds.runtime.browser.recorder import PASSWORD, Recorder

TARGETS = {(100, 20): ({"css": "#q"}, False), (100, 80): ({"css": "input[name=\"password\"]"}, True),
           (300, 300): ({"xy": [300, 300], "fragile": True}, False)}  # fmt: skip


def recorder(focused=False):
    """focused: whether the page's focused element is a password input, or a list of answers in order."""
    steps, answers = [], focused if isinstance(focused, list) else None

    async def pick(x, y):
        return TARGETS[(round(x), round(y))]

    async def focused_password():
        return answers.pop(0) if answers is not None else focused

    async def emit(step):
        steps.append(step)

    return Recorder(pick, focused_password, emit), steps


def mouse(event, x, y):
    return {"type": "mouse", "event": event, "x": x, "y": y, "button": "left", "clickCount": 1}


def keys(text):
    out = []
    for ch in text:
        out += [{"type": "key", "event": "keyDown", "key": ch, "code": "", "modifiers": 0},
                {"type": "key", "event": "char", "key": ch, "text": ch}, {"type": "key", "event": "keyUp", "key": ch}]  # fmt: skip
    return out


async def play(rec, *msgs):
    for m in msgs:
        await rec.feed(m)


async def test_nothing_is_recorded_until_record_is_on():
    rec, steps = recorder()
    await play(rec, mouse("mousePressed", 100, 20), mouse("mouseReleased", 100, 20), *keys("hi"))
    assert steps == []


async def test_click_type_password_and_enter():
    rec, steps = recorder()
    await play(
        rec,
        {"type": "record", "on": True},
        {"type": "navigate", "url": "https://example.org/login"},
        mouse("mousePressed", 100, 20), mouse("mouseReleased", 101, 21),
        *keys("alice"),
        {"type": "key", "event": "keyDown", "key": "Backspace", "code": "Backspace", "modifiers": 0},
        *keys("e"),
        mouse("mousePressed", 100, 80), mouse("mouseReleased", 100, 80),
        *keys("hunter2"),
        {"type": "key", "event": "keyDown", "key": "Shift", "code": "ShiftLeft", "modifiers": 8},
        {"type": "key", "event": "keyDown", "key": "Enter", "code": "Enter", "modifiers": 0},
        {"type": "record", "on": False},
    )  # fmt: skip
    assert steps == [
        {"type": "goto", "value": "https://example.org/login"},
        {"type": "click", "target": {"css": "#q"}},
        {"type": "type", "value": "alice"},
        {"type": "click", "target": {"css": 'input[name="password"]'}},
        {"type": "type", "value": PASSWORD},
        {"type": "press", "key": "Enter"},
    ]
    assert "hunter2" not in repr(steps) and "hunter2" not in repr(vars(rec))
    assert all(Step.model_validate(s) for s in steps)


async def test_after_a_tab_the_focused_element_decides_and_shortcuts_are_presses():
    rec, steps = recorder(focused=[False] * len("bob") + [True])
    await play(rec, {"type": "record", "on": True}, mouse("mousePressed", 100, 20), mouse("mouseReleased", 100, 20),
               *keys("bob"), {"type": "key", "event": "keyDown", "key": "Tab", "code": "Tab", "modifiers": 0},
               *keys("secret"), {"type": "key", "event": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2},
               {"type": "record", "on": False})  # fmt: skip
    assert steps[1:] == [{"type": "type", "value": "bob"}, {"type": "press", "key": "Tab"},
                         {"type": "type", "value": PASSWORD}, {"type": "press", "key": "Control+a"}]  # fmt: skip


async def test_wheel_ticks_merge_into_one_scroll_and_a_drag_is_no_click():
    rec, steps = recorder()
    await play(rec, {"type": "record", "on": True},
               {"type": "wheel", "x": 5, "y": 5, "deltaX": 0, "deltaY": 100},
               {"type": "wheel", "x": 5, "y": 5, "deltaX": 0, "deltaY": 100},
               mouse("mousePressed", 300, 300), mouse("mouseReleased", 400, 300),
               mouse("mousePressed", 300, 300), mouse("mouseReleased", 300, 300),
               {"type": "record", "on": False})  # fmt: skip
    assert steps == [{"type": "scroll", "value": "0,200"},
                     {"type": "click", "target": {"xy": (300.0, 300.0), "fragile": True}}]  # fmt: skip


async def test_a_phones_tap_is_a_click():
    rec, steps = recorder()
    await play(rec, {"type": "record", "on": True}, {"type": "touch", "event": "touchStart", "x": 100, "y": 20},
               {"type": "touch", "event": "touchEnd", "x": 0, "y": 0}, {"type": "record", "on": False})  # fmt: skip
    assert steps == [{"type": "click", "target": {"css": "#q"}}]


def enter():
    return {"type": "key", "event": "keyDown", "key": "Enter", "code": "Enter", "modifiers": 0}


async def test_after_enter_a_password_field_the_page_focused_itself_is_never_kept():
    """A login whose Enter moves the focus to the password input (no click, no Tab): the page decides per run."""
    rec, steps = recorder(focused=[False] * len("alice") + [True])
    await play(rec, {"type": "record", "on": True}, mouse("mousePressed", 100, 20), mouse("mouseReleased", 100, 20),
               *keys("alice"), enter(), *keys("hunter2"), {"type": "record", "on": False})  # fmt: skip
    assert steps[1:] == [{"type": "type", "value": "alice"}, {"type": "press", "key": "Enter"},
                         {"type": "type", "value": PASSWORD}]  # fmt: skip
    assert "hunter2" not in repr(steps) and "hunter2" not in repr(vars(rec))


async def test_a_password_field_focused_before_record_or_after_a_goto_is_never_kept():
    rec, steps = recorder(focused=True)  # autofocus, or the person clicked it before pressing Record
    await play(rec, {"type": "record", "on": True}, *keys("hunter2"),
               {"type": "navigate", "url": "https://example.org/next"}, *keys("s3cret"),
               {"type": "record", "on": False})  # fmt: skip
    assert steps == [{"type": "type", "value": PASSWORD}, {"type": "goto", "value": "https://example.org/next"},
                     {"type": "type", "value": PASSWORD}]  # fmt: skip
    assert "hunter2" not in repr(steps) and "s3cret" not in repr(steps)


async def test_focus_switch_inside_a_typing_run_keeps_the_password_out():
    rec, steps = recorder(focused=[False, True])
    await play(rec, {"type": "record", "on": True}, *keys("xsafe"), {"type": "record", "on": False})
    assert steps == [{"type": "type", "value": "x"}, {"type": "type", "value": PASSWORD}]
