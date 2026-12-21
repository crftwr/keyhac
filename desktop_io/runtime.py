"""What driving the desktop needs, whoever is driving it.

`Runtime` holds the platform services - input, focus, windows, the clipboard,
the event loop - and the lock that serializes output against the keyboard hook.
`Keymap` is a Runtime with key tables on it.  The element and action layers
(`ui`, `act`, `fill`, `wait`, `action`) reach the desktop through the Runtime and
never import `keymap`, so an application with no key tables can use them.
tests/test_runtime.py holds that line.
"""

import threading

from desktop_io.input import InputContext
from desktop_io.vk import get_key_names, init_key_names
from desktop_io.platform.base import FocusProvider, InputHook


class Runtime:
    """The platform services one process drives the desktop with.

    One per process: the newest one constructed is what `get_instance()`
    answers.  It sends input but tracks no physical keys: `_modifier` stays 0
    unless a subclass that handles the hook's events maintains it, as Keymap
    does, and held modifiers are only released around output when it is
    maintained.

    lazydocs: ignore
    """

    _instance = None

    @staticmethod
    def get_instance() -> "Runtime":
        """The process's Runtime, or None before one has been created.

        lazydocs: ignore
        """
        return Runtime._instance

    def __init__(self, hook: InputHook, focus_provider: FocusProvider,
                 platform: str):
        """lazydocs: ignore"""
        self._hook = hook
        self._focus_provider = focus_provider
        self.platform = platform  # "windows" | "mac"

        # Serializes key dispatch and virtual input against worker threads.
        # RLock: actions triggered from the hook may open an InputContext.
        self._lock = threading.RLock()

        self._modifier = 0                  # tracked modifier state
        self._vk_mod_map = {}               # vk -> modifier bit
        self._modal_input = None            # sticky key grab - InputContext._divert
        self._modal_text = None             # where the grab's text output goes

        # Wired by the application's bootstrap
        self.app_control = None             # platform AppControl
        self.window_provider = None         # platform WindowProvider (may be None)
        self.ime_provider = None            # platform ImeProvider (may be None)
        self._clipboard_provider = None     # platform ClipboardProvider (may be None)
        self._main_thread_dispatcher = None  # callable(callback) - see below

        Runtime._instance = self

    def _read_keyboard_layout(self) -> None:
        """Resolve key names and modifiers for the active layout.  Until this
        has run, a key expression cannot be sent.
        """
        init_key_names(self.platform, self._hook.keyboard_layout())
        self._vk_mod_map = dict(get_key_names().modifier_vk_map)

    def get_input_context(self, replay: bool = False) -> InputContext:
        """Get a key input context to send a batch of virtual key events.

        ```python
        with keymap.get_input_context() as ctx:
            ctx.send_key("Ctrl-C")
        ```

        Args:
            replay: Re-evaluate the injected events through the keymap
                (what the keyboard macro playback uses).

        Returns:
            An InputContext, to be used as a context manager.
        """
        return InputContext(self, replay)

    # ------------------------------------------------------------------
    # Main-thread dispatch

    def _set_main_thread_dispatcher(self, dispatcher) -> None:
        """Wired by main() with whichever loop is actually running: PuiKit's
        Backend.call_on_main_thread with the console up, the platform
        EventLoop's under --no-ui.  *dispatcher* takes a single callable.
        """
        self._main_thread_dispatcher = dispatcher

    def call_on_main_thread(self, callback) -> None:
        """Run a callback on the thread that owns the event loop.

        Thread-safe. Keyhac's own API does not need it from a worker -
        elements, windows and the verbs run on the calling thread, and what
        cannot takes itself to the loop - so this is for a platform call of
        your own that must run on the event-loop thread, or for touching
        Keyhac's own UI.

        Args:
            callback: Called with no arguments.

        Note:
            With no loop wired - Keyhac used as a library, or under test - the
            callback runs inline on the calling thread, which is what the code
            did everywhere before a dispatcher existed.
        """
        dispatcher = self._main_thread_dispatcher
        if dispatcher is None:
            callback()
            return
        dispatcher(callback)

    def char_for_key(self, vk: int, mod: int = 0) -> str | None:
        """The character a key produces on the active keyboard layout, or
        None. See `InputHook.char_for_key`.

        Safe from any thread. On macOS the answer comes from `NSEvent.characters`,
        which reads the current input source (TIS); off the main thread, after
        the input source has changed, macOS 27 stops the whole process
        (`dispatch_assert_queue` in `TISCopyCurrentKeyboardLayoutInputSource`,
        Yorozu, 2026-12-21). So it is taken to the event-loop thread, as
        `get_ime_status` is. A loop that does not answer in time reads None.

        lazydocs: ignore
        """
        try:
            return self._on_loop(lambda: self._hook.char_for_key(vk, mod))
        except Exception:
            return None

    def cursor_pos(self) -> tuple[int, int] | None:
        """The pointer position in portable top-left screen pixels - the same
        space `WindowHandle.frame_px()` and `screen_frames()` report, so the
        three compare directly. None where the platform does not offer it.

        lazydocs: ignore
        """
        try:
            return self._hook.cursor_pos()
        except (NotImplementedError, Exception):
            return None

    # ------------------------------------------------------------------
    # Window access (config-facing; see desktop_io.platform.base.Window)

    def get_active_window(self):
        """Get the frontmost window.

        Returns:
            A Window, or None when there is none (or the platform has no
            window support).

        Note:
            Safe from any thread. Keyhac's own windows do not exist here:
            with one of them in front, this answers None.
        """
        if self.window_provider is None:
            return None
        return self.window_provider.get_active_window()

    def list_windows(self) -> list:
        """List the visible top-level windows.

        Returns:
            Window objects, front-most first where the OS says so.

        Note:
            Safe from any thread. Keyhac's own windows are not listed.
        """
        if self.window_provider is None:
            return []
        return self.window_provider.list_windows()

    def find_window(self, app: str = None, title: str = None,
                    class_name: str = None):
        """Find the first visible window matching the given patterns.

        Matching is exactly define_keytable's: case-insensitive, fnmatch
        wildcards, "|" alternation, ".exe" optional, and all the conditions
        given must match.

        Args:
            app: Application name pattern.
            title: Window title pattern.
            class_name: Win32 window class name pattern (Windows only).

        Returns:
            A Window, or None when nothing matches.

        Note:
            Safe from any thread. Keyhac's own windows never match.
        """
        if self.window_provider is None:
            return None
        return self.window_provider.find_window(
            app=app, title=title, class_name=class_name)


    def screen_frames(self) -> list:
        """Get the frame of every screen.

        Returns:
            One (x, y, w, h) tuple per screen, primary first, in the shared
            top-left-origin coordinate space.

        Note:
            Thread-safe - callable from a ThreadedAction.run().
        """
        if self.window_provider is None:
            return []
        return self.window_provider.screen_frames()

    def screen_work_frames(self) -> list:
        """Get the work area of every screen.

        Returns:
            screen_frames() minus the menu bar and Dock (macOS) or the taskbar
            (Windows), in the same order.

        Note:
            Safe from any thread. The macOS implementation is an AppKit
            query, so it is taken to the event-loop thread.
        """
        if self.window_provider is None:
            return []
        return self._on_loop(self.window_provider.screen_work_frames)

    def window_frames(self) -> list:
        """Get the frames of all normal on-screen windows.

        Returns:
            One (x, y, w, h) tuple per window, in the same coordinate space as
            screen_frames().

        Note:
            Thread-safe, and cheaper than list_windows(): no window is
            asked anything.
        """
        if self.window_provider is None:
            return []
        return self.window_provider.window_frames()

    # ------------------------------------------------------------------
    # IME access (config-facing; see desktop_io.platform.base.ImeProvider)

    def get_ime_status(self) -> bool | None:
        """Get whether the IME is on for whatever holds the input focus.

        There is no window argument on purpose: macOS can only ever address
        the current input source, so naming a window would mean two different
        contracts on the two OSes.

        Returns:
            True when the IME is on, False when it is off, or None when the
            state cannot be determined - no IME is installed or reachable, or
            (Windows) a TSF-only IME does not answer the IMM32 query.

        Note:
            Safe from any thread; it is taken to the event-loop thread,
            where macOS's input-source API has to run.  "Off" is the same
            answer for two different
            situations, on both OSes: an IME that is installed and closed,
            and no IME in the picture at all - a plain keyboard layout on
            Windows, a plain layout or an input method's Roman mode on macOS.
        """
        if self.ime_provider is None:
            return None
        return self._on_loop(self.ime_provider.get_status)

    def set_ime_status(self, on: bool) -> bool:
        """Turn the IME on or off for whatever holds the input focus.

        Args:
            on: True to turn the IME on, False to turn it off.

        Returns:
            Whether the requested state was actually reached - the result is
            read back rather than assumed, so False means the IME declined or
            there was none to ask.

        Note:
            Safe from any thread, like get_ime_status().  It takes effect
            **at once** - unlike key
            output, which `InputContext` only queues for the application.
            Wrapping a `send_key` batch in "off ... back on" therefore does
            not work: the restore lands before the keys do and they are
            composed anyway.  Use `InputContext.send_text` for literal text,
            which the IME does not intercept.

            The two OSes differ in how far "on" reaches:
            macOS selects a Japanese input source even from a US layout,
            while Windows only opens an IME that the focused window is
            already typing under - asking for "on" while a plain layout like
            en-US is active returns False rather than switching the input
            language, which is the user's own Win+Space to give.

            Whether a change also affects other applications is the user's
            OS setting ("Let me use a different input method for each app
            window" on Windows, "Automatically switch to a document's input
            source" on macOS), not something Keyhac decides.
        """
        if self.ime_provider is None:
            return False
        return self._on_loop(lambda: self.ime_provider.set_status(on))

    @staticmethod
    def _on_loop(func):
        """Run `func` on the event-loop thread, from wherever it is called.

        For the few platform calls that cannot run anywhere else - the macOS
        work area (NSScreen) and input source (TIS, also behind
        `char_for_key`). Everything else in the
        API runs on its caller's thread (issue #173), so with these an
        action never has to know which thread it is on. The clipboard does
        the same through `main_thread_only`.
        """
        from desktop_io.wait import evaluate_on_main_thread
        return evaluate_on_main_thread(func)

    def app_control_running_apps(self):
        """[(app_name, pid)] via the platform (empty when unavailable).

        lazydocs: ignore
        """
        if self.platform == "mac":
            from desktop_io.platform.mac.uielement import UIElement
            return UIElement.get_running_applications()
        return []

    @property
    def ui(self):
        """The action-facing UI API - see doc/action-api.md.

        Reading and driving another application's elements: finding windows,
        searching trees, waiting for the screen to change, filling fields.
        Deliberately a separate namespace from the configuration API, and
        deliberately method-style, so `from keyhac import *` does not acquire a
        dozen generic verbs that only mean something inside an action.
        """
        if getattr(self, "_ui", None) is None:
            from desktop_io.ui import UI
            self._ui = UI(self)
        return self._ui

    @property
    def clipboard(self):
        """The OS clipboard - get_text() / set_text(), or None if unwired.

        lazydocs: ignore
        """
        return self._clipboard_provider
