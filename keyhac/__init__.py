"""Keyhac 2 - Python-scriptable keyboard customization for Windows and macOS.

Configuration files do `from keyhac import *` and get the user-facing API.
"""

__version__ = "2.10.1"

# First: the library's loggers take their name as its modules are imported.
from desktop_io import log as _library_log
_library_log.set_root("keyhac")

from desktop_io.api_marks import DEPRECATED_APIS, PREVIEW_APIS, own_package
own_package("keyhac")

from keyhac.core.keymap import Keymap
from desktop_io.key import KeyCondition, KeyTable
from desktop_io.focus import FocusCondition
from desktop_io.input import InputContext
from keyhac.core.log import getLogger, Console
from keyhac.core.action import (
    ThreadedAction, LaunchApplication, InputText,
    StartRecordingKeys, StopRecordingKeys, ToggleRecordingKeys,
    PlaybackRecordedKeys,
)
from keyhac.core.clipboard_history import ClipboardHistory
from keyhac.core.candidate import Candidate, CandidatePreview
from keyhac.core.source import CallableSource, ChooserPage, CandidateSource
from keyhac.core.sources import (
    ActionsSource,
    ApplicationsSource,
    BrowserBookmarksSource,
    BrowserTabsSource,
    ClipboardHistorySource,
    KeyBindingsSource,
    MenuItemsSource,
    WindowControlsSource,
    ClipboardToolsSource,
    SnippetsSource,
)
# The action API is reached through keymap.ui and UINode's own methods (see
# doc/action-api.md); only the node type and the two exceptions an action has
# to be able to catch are named here.
from desktop_io.uitree import StaleElement, UINode, Unresponsive
from desktop_io.wait import WaitTimeout
from desktop_io.fill import FillFailed
from desktop_io.action import ActionCancelled
from keyhac.actions import (
    ActivateApplication,
    ActivateWindow,
    MouseButtonClick,
    MouseButtonDown,
    MouseButtonUp,
    MouseHorizontalWheel,
    MouseMove,
    MouseWheel,
    MoveWindow,
    ReportCaretAnchor,
    SnapWindow,
    ChooserAction,
    DateTimeSnippet,
    ShowCandidates,
    ShowClipboardHistory,
    ShowClipboardSnippets,
    ShowClipboardTools,
)
from desktop_io.platform.base import Focus, KeyEvent

# The one list of what a config or an extension can import. Its order is
# doc/config-api.md's, grouped the way doc/configuration.md introduces the API, so
# someone reading top to bottom meets the keymap first and the leaf actions last.
# tools/public_api.py derives the rest, and tests/test_public_api.py checks it.
__all__ = [
    # The engine and its collaborators
    "Keymap",
    "KeyTable",
    "KeyCondition",
    "FocusCondition",
    "InputContext",
    "Focus",
    "KeyEvent",
    # Actions
    "ThreadedAction",
    "InputText",
    "LaunchApplication",
    "ActivateApplication",
    "ActivateWindow",
    "MoveWindow",
    "SnapWindow",
    "MouseMove",
    "MouseButtonDown",
    "MouseButtonUp",
    "MouseButtonClick",
    "MouseWheel",
    "MouseHorizontalWheel",
    "StartRecordingKeys",
    "StopRecordingKeys",
    "ToggleRecordingKeys",
    "PlaybackRecordedKeys",
    # Clipboard
    "ClipboardHistory",
    # Candidate window: sources are values, so several share one hotkey.
    "ChooserAction",
    "ShowCandidates",
    "Candidate",
    "CandidatePreview",
    "CandidateSource",
    "CallableSource",
    "ChooserPage",
    "ActionsSource",
    "ApplicationsSource",
    "BrowserBookmarksSource",
    "BrowserTabsSource",
    "ClipboardHistorySource",
    "KeyBindingsSource",
    "MenuItemsSource",
    "WindowControlsSource",
    "SnippetsSource",
    "ClipboardToolsSource",
    "ShowClipboardHistory",
    "ShowClipboardSnippets",
    "ShowClipboardTools",
    "DateTimeSnippet",
    # Logging and diagnostics
    "getLogger",
    "Console",
    "ReportCaretAnchor",
    # The action API, documented in doc/action-api.md
    "UINode",
    "WaitTimeout",
    "FillFailed",
    "ActionCancelled",
    "StaleElement",
    "Unresponsive",
    # Which APIs carry a mark (desktop_io/api_marks.py)
    "PREVIEW_APIS",
    "DEPRECATED_APIS",
    "__version__",
]
