"""Keys marked to reach the application as they are (InputHook.as_is)."""

import sys

import pytest

if sys.platform != "win32":
    pytest.skip("Windows-only platform layer", allow_module_level=True)

from desktop_io.platform.win import hook as hook_module  # noqa: E402


def _deliver(monkeypatch, hook, tag):
    """What the engine is told of a key-down of 'A' that carries `tag`."""
    told = []
    key = type("_Kbd", (), {"vkCode": 0x41, "dwExtraInfo": tag})()
    monkeypatch.setattr(hook_module.ctypes, "cast",
                        lambda *_args: type("_P", (), {"contents": key})())
    monkeypatch.setattr(hook_module.user32, "CallNextHookEx", lambda *_args: 0)
    hook._on_key = lambda event: told.append(event.kind) or True
    consumed = hook._hook_proc(0, 0x0100, 0)  # HC_ACTION, WM_KEYDOWN
    return told, consumed


class _AsIs(hook_module.WinInputHook):
    as_is = True


@pytest.mark.parametrize("kind, tag, told", [
    (hook_module.WinInputHook, hook_module.EXTRA_INFO_AS_IS, []),
    (hook_module.WinInputHook, hook_module.EXTRA_INFO_OWN, []),
    (hook_module.WinInputHook, 0x1234, ["real"]),
    (_AsIs, hook_module.EXTRA_INFO_AS_IS, []),
    # What Keyhac makes of the person's keys is the person's, to the others.
    (_AsIs, hook_module.EXTRA_INFO_OWN, ["real"])])
def test_who_is_told_of_what(monkeypatch, kind, tag, told):
    assert _deliver(monkeypatch, kind(), tag) == (told, int(bool(told)))


@pytest.mark.parametrize("kind, tag", [
    (hook_module.WinInputHook, hook_module.EXTRA_INFO_OWN),
    (_AsIs, hook_module.EXTRA_INFO_AS_IS)])
def test_what_is_sent_carries_the_mark(monkeypatch, kind, tag):
    sent = []

    def send_input(count, inputs, size):
        sent.extend(inputs[i].union.ki.dwExtraInfo for i in range(count))
        return count
    monkeypatch.setattr(hook_module.user32, "SendInput", send_input)
    hook = kind()
    hook.send([(0x41, True), (0x41, False)])
    hook.send_text("a")
    assert set(sent) == {tag}
