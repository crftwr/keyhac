"""Writing into the UI (desktop_io/fill.py).

Hermetic on every platform: the fake element implements the same small
protocol the real ones do, and the fake clipboard stands in for the provider.
The behaviours pinned here are the ones that failed live while this was being
written - the clipboard restored before the application had read it, and a
setup error reported as "this mechanism does not work".
"""

import pytest

from keyhac.core import fill
from keyhac.core.fill import (
    FillFailed, preserve_clipboard, press, read_value, set_checked, set_text,
)


class FakeClipboard:
    def __init__(self, text=None):
        self.text = text
        self.writes = []

    def get_text(self):
        return self.text

    def set_text(self, s, concealed=False):
        self.text = s
        self.writes.append(s)
        self.concealed_writes = getattr(self, "concealed_writes", [])
        if concealed:
            self.concealed_writes.append(s)


class ConcealedClipboard(FakeClipboard):
    """Holds a password manager's copy."""

    def is_concealed(self):
        return True


class FakeField:
    """A field whose mechanisms can be made to fail independently."""

    def __init__(self, value="", focusable=True, accepts_set_value=True,
                 role="AXTextField", actions=("AXPress",), focusable_after=0,
                 focus_inside=False):
        self.value = value
        self.focusable = focusable
        self.accepts_set_value = accepts_set_value
        self.role = role
        self.focused = False
        self.presses = 0
        self.focus_asks = 0
        #: Asks to refuse before the focus lands, standing in for a document
        #: that has only just come to the front.
        self.focusable_after = focusable_after
        #: Stands in for a control whose focus lands on a part of itself: it
        #: never has the focus strictly, only inside.
        self.focus_inside = focus_inside
        self._actions = list(actions)

    def describe(self):
        return {"role": self.role, "name": None, "value": self.value,
                "identifier": None, "rect": None}

    def children(self):
        return []

    def identity_key(self):
        return id(self)

    def set_focus(self):
        """Ask, and answer nothing - the post-split platform shape.

        The two doubles in test_sources.py and test_ui_api.py deliberately
        keep the old shape, where set_focus() returned the verdict itself, so
        that fill's compatibility path is exercised too.
        """
        self.focus_asks += 1
        self.focused = self.focusable and self.focus_asks > self.focusable_after

    def has_focus(self):
        return self.focused

    def contains_focus(self):
        #: A control that hands its focus to a part of itself never has it
        #: strictly - only inside. `focus_inside` stands in for a combo box.
        return self.focused or (self.focus_inside
                                and self.focus_asks > self.focusable_after)

    def set_value(self, text):
        if self.accepts_set_value:
            self.value = text
        return self.accepts_set_value

    def get_action_names(self):
        return list(self._actions)

    def perform_action(self, name):
        self.presses += 1
        if self.role == "AXCheckBox":
            self.value = 0 if self.value else 1


@pytest.fixture
def wired(engine, monkeypatch):
    """A Keymap with a fake clipboard, and typing captured rather than sent."""
    fixture = engine(lambda keymap: None)
    keymap = fixture.keymap
    clipboard = FakeClipboard("what the user had copied")
    monkeypatch.setattr(type(keymap), "clipboard",
                        property(lambda self: clipboard), raising=False)
    return keymap, clipboard


# -- clipboard ---------------------------------------------------------------

def test_preserve_clipboard_restores(wired):
    _keymap, clipboard = wired
    with preserve_clipboard():
        clipboard.set_text("scratch")
        assert clipboard.get_text() == "scratch"
    assert clipboard.get_text() == "what the user had copied"


def test_an_empty_clipboard_does_not_keep_what_was_pasted(wired):
    _keymap, clipboard = wired
    clipboard.text = None
    with preserve_clipboard():
        clipboard.set_text("scratch")
    assert not clipboard.get_text()


def test_preserve_clipboard_restores_after_an_exception(wired):
    _keymap, clipboard = wired
    with pytest.raises(ValueError):
        with preserve_clipboard():
            clipboard.set_text("scratch")
            raise ValueError("boom")
    assert clipboard.get_text() == "what the user had copied"


def test_preserve_clipboard_keeps_a_password_concealed(engine, monkeypatch):
    # Restored without its marker, a password manager's copy would land in
    # every clipboard history - ours included.
    keymap = engine(lambda keymap: None).keymap
    clipboard = ConcealedClipboard("hunter2")
    monkeypatch.setattr(type(keymap), "clipboard",
                        property(lambda self: clipboard), raising=False)
    with preserve_clipboard():
        clipboard.set_text("scratch")
    assert clipboard.get_text() == "hunter2"
    assert clipboard.concealed_writes == ["hunter2"]


# -- focus -------------------------------------------------------------------

@pytest.fixture
def brief_focus_timeout(monkeypatch):
    """Keep the focus wait real but short, so the suite does not pay for it."""
    monkeypatch.setattr(fill, "FOCUS_TIMEOUT", 0.2)


def test_focus_that_lands_late_is_not_a_failure(wired, brief_focus_timeout):
    """The bug: the check used to happen in the same breath as the write.

    A document that has just been brought to the front takes the focus a beat
    later than it is asked, and one instant check reported that as a failure.
    """
    field = FakeField(focusable_after=3)
    assert fill.focus(field) is True
    assert field.focus_asks > 3


def test_focus_that_never_lands_still_answers_false(wired, brief_focus_timeout):
    field = FakeField(focusable=False)
    assert fill.focus(field) is False


def test_a_zero_timeout_asks_exactly_once(wired):
    field = FakeField(focusable_after=3)
    assert fill.focus(field, timeout=0) is False
    assert field.focus_asks == 1


def test_the_loop_thread_asks_once_rather_than_raising(wired, monkeypatch):
    """Waiting is refused there; answering is not.

    `wait_for` raises on the event-loop thread, and this used to answer
    without waiting at all - so the guard has to be here, not a RuntimeError
    where callers previously got a bool.
    """
    monkeypatch.setattr(fill, "on_loop_thread", lambda: True)
    field = FakeField(focusable_after=3)
    assert fill.focus(field) is False
    assert field.focus_asks == 1


def test_a_control_that_focuses_a_part_of_itself_is_not_the_target(
        wired, brief_focus_timeout):
    """A Windows combo box focuses its Edit child, so it never holds the focus
    itself. That is a False here on purpose: core does not keep a list of the
    roles that behave this way, because the list is platform data and this
    layer has never invented a portable vocabulary for platform data. The
    action names the part instead - measured, the part is in the tree with an
    identifier, takes the focus strictly, and its value reads back on the
    combo box too.
    """
    combo = FakeField(role="ComboBox", focusable=False, focus_inside=True)
    assert fill.focus(combo) is False


def test_a_container_that_merely_holds_the_focus_is_not_the_target_either(
        wired, brief_focus_timeout):
    """The same answer for the shape that must never be allowed: everything
    that contains the focused field also contains the focus - the `<div>`
    around it, the document, the panes above. One rule covers both."""
    group = FakeField(role="AXGroup", focusable=False, focus_inside=True)
    assert fill.focus(group) is False


def test_the_write_is_refused_before_anything_is_typed(wired,
                                                       brief_focus_timeout):
    group = FakeField(role="AXGroup", focusable=False, focus_inside=True)
    with pytest.raises(fill.FillFailed) as caught:
        fill.set_text(group, "hello")
    # Empty `attempted` is the precondition failure: nothing was written, so
    # no keystroke went anywhere else either.
    assert caught.value.attempted == ()


def test_the_refusal_says_the_focus_went_inside(wired, brief_focus_timeout):
    """contains_focus() earns its keep as diagnosis, not as permission.

    "Could not focus the field" is true and useless on its own; the author
    needs to know their selector named the wrapper of the thing they meant.
    """
    combo = FakeField(role="ComboBox", focusable=False, focus_inside=True)
    with pytest.raises(fill.FillFailed) as caught:
        fill.set_text(combo, "hello")
    assert "landed inside it" in str(caught.value)
    assert caught.value.attempted == ()


def test_a_refusal_with_the_focus_elsewhere_does_not_claim_it_went_inside(
        wired, brief_focus_timeout):
    field = FakeField(focusable=False)
    with pytest.raises(fill.FillFailed) as caught:
        fill.set_text(field, "hello")
    assert "landed inside it" not in str(caught.value)


def test_an_element_of_the_old_shape_still_answers(wired, brief_focus_timeout):
    """set_focus() returning the verdict itself - what the platform layer did
    before it was split, and what a duck-typed element may still do."""

    class OldShape:
        role = "AXTextField"

        def __init__(self, lands):
            self.lands = lands

        def describe(self):
            return {"role": self.role, "value": ""}

        def set_focus(self):
            return self.lands

    assert fill.focus(OldShape(lands=True)) is True
    assert fill.focus(OldShape(lands=False)) is False


# -- set_text ----------------------------------------------------------------

def test_refuses_to_write_when_focus_does_not_land(wired, brief_focus_timeout):
    field = FakeField(focusable=False)
    with pytest.raises(FillFailed, match="could not focus") as raised:
        set_text(field, "REC-001")
    assert field.value == ""
    # The empty tuple is what tells a caller nothing was written, which is why
    # this refusal is a precondition failure rather than a half-done write.
    assert raised.value.attempted == ()


def test_a_field_that_takes_the_focus_late_is_still_written(
        wired, brief_focus_timeout):
    field = FakeField(focusable_after=3)
    assert set_text(field, "REC-001", methods=("set_value",)) == "set_value"
    assert field.value == "REC-001"


def test_set_value_method_writes_and_verifies(wired):
    field = FakeField()
    assert set_text(field, "REC-001", methods=("set_value",)) == "set_value"
    assert field.value == "REC-001"


def test_falls_back_to_the_next_mechanism(wired, monkeypatch):
    """A mechanism that writes nothing must not end the attempt."""
    field = FakeField(accepts_set_value=False)
    calls = []

    def fake_paste(text, clear, confirm, settle=False):
        calls.append("paste")
        field.value = text
        return confirm()

    monkeypatch.setattr(fill, "_paste", fake_paste)
    assert set_text(field, "REC-001", methods=("set_value", "paste"),
                    timeout=0.3) == "paste"
    assert calls == ["paste"]
    assert field.value == "REC-001"


def test_failure_says_why_each_mechanism_failed(wired, monkeypatch):
    """A setup error used to be swallowed and reported as "does not work",
    which sent a live investigation in the wrong direction for an hour."""
    field = FakeField(accepts_set_value=False)

    def exploding_paste(text, clear, confirm, settle=False):
        raise RuntimeError("init_key_names() has not been called yet")

    monkeypatch.setattr(fill, "_paste", exploding_paste)
    with pytest.raises(FillFailed) as caught:
        set_text(field, "REC-001", methods=("set_value", "paste"), timeout=0.2)

    message = str(caught.value)
    assert "set_value: wrote nothing readable" in message
    assert "init_key_names" in message
    assert caught.value.attempted == ("set_value", "paste")


def test_verify_off_accepts_whatever_happened(wired):
    field = FakeField(accepts_set_value=False)
    assert set_text(field, "REC-001", methods=("set_value",), verify=False) \
        == "set_value"


def test_unverified_paste_holds_the_clipboard_before_restoring(wired, monkeypatch):
    """The read-back is also what says the target has taken the pasteboard.

    With verify=False there is none, and the restore used to go out in the same
    breath as Ctrl-V: the field then received whatever had been on the
    clipboard *before*, which reads as a successful paste of the wrong text.
    Seen live on Windows 11 (Notepad, tools/uia_pass.py) - the document ended
    up holding a shell command copied an hour earlier.
    """
    _keymap, clipboard = wired
    field = FakeField(accepts_set_value=False)
    events = []

    real_set_text = clipboard.set_text

    def record(text):
        events.append(("clipboard", text))
        real_set_text(text)

    monkeypatch.setattr(clipboard, "set_text", record)
    monkeypatch.setattr(fill.time, "sleep",
                        lambda seconds: events.append(("sleep", seconds)))

    assert set_text(field, "REC-001", methods=("paste",), verify=False) == "paste"
    assert events == [("clipboard", "REC-001"),
                      ("sleep", fill.PASTE_SETTLE),
                      ("clipboard", "what the user had copied")]


def test_a_field_that_already_reads_as_the_text_holds_the_clipboard(wired, monkeypatch):
    """Reading back the text proves nothing when it was there before.

    Seen live in Chrome: a contenteditable whose value had been set through
    accessibility read as the text, so the clipboard went back at once, and
    the paste that arrived a moment later was of the old clipboard.
    """
    _keymap, clipboard = wired
    field = FakeField(value="REC-001")
    held = []
    monkeypatch.setattr(fill.time, "sleep", lambda seconds: held.append(
        (seconds, clipboard.get_text())))

    assert set_text(field, "REC-001", methods=("paste",)) == "paste"
    assert (fill.PASTE_SETTLE, "REC-001") in held
    assert clipboard.get_text() == "what the user had copied"


def test_what_is_pasted_is_concealed_and_the_clipboard_put_back(wired):
    """Borrowed, never copied by the user: a clipboard history keeps none of it."""
    _keymap, clipboard = wired
    assert fill._paste("REC-001", clear=False, confirm=lambda: True) is True
    assert clipboard.concealed_writes == ["REC-001"]
    assert clipboard.get_text() == "what the user had copied"


def test_a_provider_without_concealed_still_pastes(wired):
    _keymap, clipboard = wired

    def plain(s):
        clipboard.text = s
        clipboard.writes.append(s)
    clipboard.set_text = plain
    assert fill._paste("REC-001", clear=False, confirm=lambda: True) is True
    assert "REC-001" in clipboard.writes
    assert clipboard.get_text() == "what the user had copied"


def test_verified_paste_does_not_pay_the_settle(wired, monkeypatch):
    """confirm() is the better signal, so the fixed delay is not also spent."""
    slept = []
    monkeypatch.setattr(fill.time, "sleep", lambda seconds: slept.append(seconds))
    assert fill._paste("REC-001", clear=True, confirm=lambda: True) is True
    assert slept == []


def test_read_value(wired):
    assert read_value(FakeField(value="x")) == "x"


# -- checkbox ----------------------------------------------------------------

def test_checkbox_is_read_before_it_is_pressed(wired):
    """Pressing blindly toggles, so a rerun would undo the first run."""
    box = FakeField(value=0, role="AXCheckBox", actions=("AXPress",))
    assert set_checked(box, True) is True         # pressed
    assert box.value == 1 and box.presses == 1
    assert set_checked(box, True) is False        # already right: no press
    assert box.presses == 1
    assert set_checked(box, False) is True
    assert box.value == 0 and box.presses == 2


def test_checkbox_accepts_the_platforms_various_truths(wired):
    for value, checked in (("1", True), ("true", True), ("on", True),
                           ("0", False), (2, False), (None, False)):
        box = FakeField(value=value, role="AXCheckBox")
        assert fill._is_checked(box) is checked, value


class ChromiumCheckBox(FakeField):
    """Edge's checkbox under UIA: Value is implemented and always "", and the
    state is in ToggleState - measured on Windows 11 (PR #188)."""

    def __init__(self, toggle_state=0):
        super().__init__(value="", role="CheckBox", actions=("Toggle",))
        self.toggle_state = toggle_state

    def get_attribute_value(self, name):
        return self.toggle_state if name == "ToggleState" else None

    def perform_action(self, name):
        self.presses += 1
        self.toggle_state = 1 - self.toggle_state


def test_an_empty_value_falls_through_to_the_toggle_state(wired):
    """Reading "" as unchecked made every press look like it failed."""
    assert fill._is_checked(ChromiumCheckBox(toggle_state=1)) is True
    box = ChromiumCheckBox(toggle_state=0)
    assert set_checked(box, True) is True
    assert box.toggle_state == 1 and box.presses == 1
    assert set_checked(box, True) is False


# -- press -------------------------------------------------------------------

def test_press_uses_whichever_action_the_platform_offers(wired):
    for actions in (("AXPress",), ("Invoke",), ("Toggle",)):
        button = FakeField(actions=actions)
        press(button)
        assert button.presses == 1


def test_press_reports_an_element_that_cannot_be_pressed(wired):
    with pytest.raises(FillFailed, match="no press action"):
        press(FakeField(actions=()))
