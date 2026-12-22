"""Cancelling a running action with Esc, through the keymap.

What is pinned here: an Esc that Keyhac itself injected, or a macro replayed,
must not kill the action. The rest of cancelling - the flag, wait_for
noticing, staleness - is desktop-io's to test.
"""

import threading

from keyhac.core.action import ActionCancelled, ThreadedAction
from keyhac.core.wait import wait_for
from keyhac.platform.base import KeyEvent


# -- the exception's one job -------------------------------------------------


# -- wait_for is where an action notices -------------------------------------

class Waiter(ThreadedAction):
    """Waits forever, and records how it came out."""

    def __init__(self):
        self.outcome = None
        self.cleaned_up = False
        self.started = threading.Event()

    def run(self):
        try:
            self.started.set()
            wait_for(lambda: False, timeout=30, message="something",
                     interval=0.01)
        except ActionCancelled:
            self.outcome = "cancelled"
            raise
        finally:
            # The reason cancellation unwinds rather than kills the thread:
            # progress already made has to be written down (§2.1).
            self.cleaned_up = True


# -- the key event -----------------------------------------------------------

def _escape(engine):
    from keyhac.core.vk import get_key_names
    return get_key_names().str_to_vk("Escape")


def test_only_physical_escape_cancels(engine):
    """The requirement that made this worth a test: Keyhac injects Esc itself,
    and an action that presses Escape to dismiss a dialog must not thereby kill
    itself. Translated output never reaches _on_key_event at all (the platform
    layer drops it on its own tag), so what is checked here is the other half -
    that replay-injected input is excluded too, since a macro replaying an Esc
    is not a user asking to stop."""
    e = engine(lambda keymap: None)
    action = Waiter()
    vk = _escape(e)

    with action.cancellable():
        assert e.keymap._on_key_event(KeyEvent(vk, True, "replay")) is not True
        assert action.cancelled() is False, "a replayed Esc cancelled an action"

        assert e.keymap._on_key_event(KeyEvent(vk, True, "real")) is True
        assert action.cancelled() is True


def test_escape_passes_through_when_nothing_is_running(engine):
    """Swallowing every Esc would change what the focused application sees."""
    e = engine(lambda keymap: None)
    assert e.keymap._on_key_event(KeyEvent(_escape(e), True, "real")) is not True


def test_escape_up_is_not_a_cancel(engine):
    e = engine(lambda keymap: None)
    action = Waiter()
    with action.cancellable():
        e.keymap._on_key_event(KeyEvent(_escape(e), False, "real"))
        assert action.cancelled() is False
