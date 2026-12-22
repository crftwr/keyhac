"""Keyhac's chooser sources over the Windows UI Automation element.

The element's own behavior is desktop-io's to test (its tests/test_win_uielement.py).
"""

import sys

import pytest

if sys.platform != "win32":
    pytest.skip("Windows-only platform layer", allow_module_level=True)

from keyhac.platform.win.uielement import UIElement  # noqa: E402


def _detached_element():
    """A UIElement with no COM pointer, for a method that dereferences none."""
    element = UIElement.__new__(UIElement)
    element._ptr = None
    element._native_hwnd = None
    element._window_control_type_id = None
    return element


def test_a_source_asking_for_one_gets_an_empty_list_not_an_error():
    """The whole point of answering None: MenuItemsSource in a shared config
    is a no-op here, not a crash and not a wrong list."""
    import keyhac.core.sources as src

    class _Win:
        element = _detached_element()

    class _Keymap:
        get_active_window = staticmethod(_Win)

    original = src.Keymap.get_instance
    src.Keymap.get_instance = staticmethod(lambda: _Keymap())
    try:
        assert list(src.MenuItemsSource().candidates()) == []
    finally:
        src.Keymap.get_instance = original
