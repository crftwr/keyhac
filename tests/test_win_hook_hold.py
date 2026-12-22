"""hold_input on Windows: the person's keys and clicks are dropped while a
program acts in front of them, never replayed."""

import sys

import pytest

if sys.platform != "win32":
    pytest.skip("Windows-only platform layer", allow_module_level=True)

from desktop_io.platform.base import InputReclaimed  # noqa: E402
from desktop_io.platform.win import hook as hook_module  # noqa: E402

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL = 0x0201, 0x0202, 0x020A


@pytest.fixture
def hook(monkeypatch):
    """A hook whose events are given by hand: key(vk, down) and mouse(msg)
    answer 1 for dropped, 0 for passed on."""
    current = {}
    monkeypatch.setattr(hook_module.ctypes, "cast",
                        lambda *_args: type("_P", (), {"contents": current["it"]})())
    monkeypatch.setattr(hook_module.user32, "CallNextHookEx", lambda *_args: 0)
    hook = hook_module.WinInputHook()
    hook.told, hook.clicks = [], []
    hook._on_key = lambda event: hook.told.append((event.vk, event.down)) and False
    hook._on_mouse = hook.clicks.append

    def key(vk, down=True):
        current["it"] = type("_Kbd", (), {"vkCode": vk, "dwExtraInfo": 0})()
        return hook._hook_proc(0, WM_KEYDOWN if down else WM_KEYUP, 0)

    def mouse(msg):
        current["it"] = type("_Mouse", (), {"dwExtraInfo": 0})()
        return hook._mouse_hook_proc(0, msg, 0)
    hook.key, hook.mouse = key, mouse
    return hook


def held(hook):
    asked = []
    hook.hold_input(lambda: asked.append(True))
    return asked


def test_held_keys_are_dropped_and_the_first_asks(hook):
    asked = held(hook)
    assert hook.key(0x41) == 1 and hook.key(0x42) == 1 and hook.key(0x41, False) == 1
    assert asked == [True] and hook.told == []
    hook.release_input()
    assert hook.key(0x42, False) == 1            # its down was dropped
    assert hook.key(0x42, False) == 0            # the next one passes
    assert hook.told == [(0x42, False)]


def test_a_key_pressed_before_the_hold_is_let_go_without_asking(hook):
    hook.key(0x41)
    asked = held(hook)
    assert hook.key(0x41) == 1                   # a repeat is dropped, and asks
    assert asked == [True]
    assert hook.key(0x41, False) == 0            # but its up goes on


def test_a_release_alone_does_not_ask(hook):
    hook.key(0x11)                               # Ctrl of the hotkey
    asked = held(hook)
    assert hook.key(0x11, False) == 0 and asked == []


def test_once_asked_what_is_sent_is_refused_but_ups_go(hook, monkeypatch):
    sent = []
    monkeypatch.setattr(hook_module.user32, "SendInput",
                        lambda count, inputs, size: sent.append(count) or count)
    held(hook)
    hook.send([(0x41, True), (0x41, False)])     # before asking: goes
    hook.key(0x42)
    with pytest.raises(InputReclaimed):
        hook.send([(0x43, True)])
    with pytest.raises(InputReclaimed):
        hook.send_text("x")
    with pytest.raises(InputReclaimed):
        hook.send_mouse([("move", 5, 5), ("left", True), ("left", False)])
    hook.send([(0x10, False)])                   # nothing left pressed
    hook.send_mouse([("left", False)])
    assert sent == [2, 1, 1]
    hook.release_input()
    hook.send([(0x41, True)])                    # released: goes again


def test_keys_pass_again_a_moment_after_asking_even_if_still_held(hook, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(hook_module.time, "monotonic", lambda: now[0])
    held(hook)
    hook.key(0x41)
    now[0] += hook_module.WinInputHook.HOLD_GRACE - 0.1
    assert hook.key(0x42) == 1
    now[0] += 0.2
    assert hook.key(0x43) == 0
    with pytest.raises(InputReclaimed):          # still refused until released
        hook.send([(0x44, True)])


def test_a_click_while_held_is_dropped_with_its_up_and_asks(hook):
    asked = held(hook)
    assert hook.mouse(WM_LBUTTONDOWN) == 1 and asked == [True] and hook.clicks == ["button"]
    hook.release_input()
    assert hook.mouse(WM_LBUTTONUP) == 1         # its up, after
    assert hook.mouse(WM_LBUTTONUP) == 0         # the next passes


def test_the_wheel_is_not_held(hook):
    asked = held(hook)
    assert hook.mouse(WM_MOUSEWHEEL) == 0 and asked == []


def test_nothing_held_nothing_changes(hook):
    hook.release_input()
    assert hook.key(0x41) == 0 and hook.key(0x41, False) == 0
    assert hook.mouse(WM_LBUTTONDOWN) == 0 and hook.mouse(WM_LBUTTONUP) == 0
