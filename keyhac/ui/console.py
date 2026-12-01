"""The Keyhac console window (PuiKit).

Replaces keyhac-mac's SwiftUI ConsoleWindowView / keyhac-win's ckit
ConsoleWindow with one PuiKit implementation:

- log viewer (LogView) fed from keyhac.core.log.Console, colored by level
- keyboard hook on/off toggle; re-enabling reloads the config
  (keyhac-mac behavior)
- log level selector
- "Last key" / "Focus path" inspector fields with copy buttons

The console's backend owns the process's UI event loop; the keyboard hook
shares the same native loop (CGEventTap run-loop source on macOS, the
GetMessage pump on Windows).  A permanent animation-tick callback pumps new
log lines into the view and doubles as the hook health tick.
"""

import functools
import logging
import time

from puikit import Font, Panel, Style, WindowStyle
from puikit.backends import create_backend
from puikit.layout import HSplit, Item, VSplit
from puikit.widgets import Button, Checkbox, DropDown, Label, LayoutView, LogView

from keyhac.core import log
from keyhac.core.keymap import _AUTHORING_WINDOW
from keyhac.ui.appearance import WINDOW_SURFACE, Appearance
from keyhac.ui.frame import Frame
from keyhac.ui.text import one_line

logger = log.getLogger("Console")

# Log line colors by level (matches the predecessors' scheme)
_LEVEL_COLORS = {
    logging.DEBUG: (128, 128, 128),
    logging.INFO: (200, 200, 200),
    logging.WARNING: (255, 255, 128),
    logging.ERROR: (255, 128, 128),
    logging.CRITICAL: (255, 64, 64),
}
_DEFAULT_LINE_COLOR = (220, 220, 220)


@functools.lru_cache(maxsize=None)  # a few levels at five sizes
def _log_style(level: int, ui_points: int) -> Style:
    """A log line's style. Log text is one point below the console's UI font.
    Every log style must name the font explicitly: LogView leaves a style's
    font untouched once set, but fills a font-less style with the base-size
    mono face - so a line style without it would render a point larger than
    the rest of the stream."""
    return Style(fg=_LEVEL_COLORS.get(level, _DEFAULT_LINE_COLOR),
                 font=Font(size=ui_points - 1, monospace=True))


_LEVELS = [
    ("Debug", logging.DEBUG),
    ("Info", logging.INFO),
    ("Warning", logging.WARNING),
    ("Error", logging.ERROR),
]

_HEALTH_TICK_INTERVAL = 0.1

#: How often Auto asks the OS whether it has gone light or dark. Nothing
#: announces it, and a second behind the OS's own transition is not seen.
_APPEARANCE_POLL_INTERVAL = 1.0

#: Error lines this close together are one error: a traceback arrives as many
#: ERROR lines, and the tray counts what the user would call errors.
_ERROR_BURST = 1.0


class UnreadErrors:
    """Errors the console showed while it was not on screen, counted as
    the user would count them: a traceback is many ERROR lines and one
    error, so lines closer together than _ERROR_BURST are one."""

    def __init__(self):
        self.count = 0
        self._last = None

    def line(self, level: int, seen: bool, now: float) -> None:
        # 100 is print() output, which is above ERROR numerically and is not
        # an error. `seen`: the console is the window in use as it arrives.
        if level < logging.ERROR or level == 100 or seen:
            return
        if self._last is None or now - self._last > _ERROR_BURST:
            self.count += 1
        self._last = now

    def clear(self) -> None:
        self.count = 0


def _running_action_names() -> tuple:
    """The names of the actions running now, sorted - what the tray shows."""
    from keyhac.core.action import ThreadedAction

    with ThreadedAction._running_lock:
        running = tuple(ThreadedAction._running)
    names = []
    for action in running:
        record = getattr(action, "_run_record", None)
        names.append(getattr(record, "name", None) or type(action).__name__)
    return tuple(sorted(names))


class ConsoleWindow:
    """Owns the PuiKit backend/panel; main() runs its event loop."""

    def __init__(self, keymap, hook, settings=None):
        self._keymap = keymap
        self._hook = hook
        self._console = log.Console.get_instance()
        self._last_health_tick = time.monotonic()
        self._clipboard_provider = None
        self._clipboard_history = None
        self._last_clipboard_flush = time.monotonic()
        # App settings (keyhac.core.settings): the window's shown/hidden state
        # is restored from "console_visible" and written back whenever it
        # changes (close button hides, tray "Open Console" re-shows) — the
        # keyhac-win [CONSOLE] visible behavior. None (tests) = always show.
        self._settings = settings
        self._last_visible = None
        self.appearance = Appearance(settings)
        self._last_appearance_poll = time.monotonic()
        #: Errors the console has shown while it was not on screen (#111).
        self._unread = UnreadErrors()
        #: Called with (running action names, unread error count) on every
        #: tick; the tray compares and redraws only on a change (#141, #111).
        self.state_listeners = []

        # start_hidden / is_main_window_visible shipped together in puikit
        # (PR #84); on an older puikit the console simply always starts
        # visible and nothing is persisted. PuiKit 1.39 moved visibility to
        # Backend.main_window (the Backend's own calls are deprecated).
        from puikit.backend import Backend
        self._visibility_api = (hasattr(Backend, "main_window")
                                or hasattr(Backend, "is_main_window_visible"))
        visible = True
        if settings is not None and self._visibility_api:
            visible = bool(settings.get("console_visible", True))

        self.backend = create_backend(
            "gui",
            width=100,
            height=30,
            title="Keyhac",
            # The UI font shares the base font's size; log lines are a point
            # smaller (_log_style).
            base_font=self.appearance.base_font(),
            frame_autosave_name="KeyhacConsole",
            # tool: no taskbar button / Alt-Tab entry on Windows (no-op on
            # macOS) — the tray icon is the app's sole persistent presence,
            # mirroring what activation_policy="accessory" gives macOS.
            style=WindowStyle(tool=True),
            activation_policy="accessory",       # agent app: no Dock icon (macOS)
            main_window_close="hide",            # tray-app lifecycle: close hides
            **({"start_hidden": not visible} if self._visibility_api else {}),
        )

        initial_level_index = next(
            (i for i, (_n, lvl) in enumerate(_LEVELS) if lvl == self._console.log_level), 1)

        self._hook_checkbox = Checkbox(
            "Keyboard hook", checked=hook.installed, on_change=self._on_hook_toggle)
        # Beside the hook checkbox on purpose: both switch a capability the
        # user is entitled to see the state of, and the endpoint being visibly
        # off is most of the answer to "is this thing watching me".
        #
        # The category is folded into the label rather than standing beside it
        # as its own text. A checkbox draws its box on the left and its label
        # on the right, so a separate "AI Integration:" landed between the two
        # checkboxes and read as a third peer in the row - it appeared to label
        # the box that followed it only if you already knew that was the
        # intent. A menu gets hierarchy from nesting; a flat row has to spell
        # it, and this spells the same path the menu shows.
        #
        # It said "(60 min)" for a while, since the switch turns itself off.
        # Dropped: the console logs both the arming and the timeout with the
        # duration in them, which says it once at the moment it matters instead
        # of every time the eye passes the toolbar.
        self._mcp_checkbox = Checkbox(
            "AI Integration: MCP Server", checked=keymap._mcp_server_running,
            on_change=self._on_mcp_toggle)
        self._level_dropdown = DropDown(
            [name for name, _lvl in _LEVELS],
            selected=initial_level_index,
            on_change=self._on_level_change,
            width=12,
        )
        self._log_view = LogView(max_lines=log.Console.max_lines,
                                 style=_log_style(None, self.appearance.font_points),
                                 wrap="word")
        self._last_key_label = Label("")
        self._focus_path_label = Label("")

        self.panel = Panel(self.backend)

        # Issue #7 layout: a page margin (LayoutView inset), the log and the
        # two inspector values in bordered "content"-surface panes (Frame),
        # breathing room between the rows, inspector labels on a shared fixed
        # width so the values line up, and the toolbar/label rows centered on
        # their cross axis.
        # The flexible spacer absorbs the middle, so the only visible gaps in
        # these rows are label <-> control; keep those tight.
        #
        # The fixed spacer is not decoration: at the shared 0.3 gap "Keyboard
        # hook" and the next group read as one run of text, and the checkbox
        # that belongs to which label becomes a guess. It buys the separation
        # the grouping is claiming.
        toolbar = HSplit(
            Item(self._hook_checkbox, size="content", align="center"),
            Item(Label(""), size=3),
            Item(self._mcp_checkbox, size="content", align="center"),
            Item(Label(""), weight=1),
            Item(Label("Log level:"), size="content", align="center"),
            Item(self._level_dropdown, size="content", align="center"),
            gap=0.3,
        )
        log_pane = Frame(VSplit(Item(self._log_view, weight=1)), margin_px=6)

        def _value_field(value_label):
            return Frame(VSplit(Item(value_label, weight=1)), margin_px=4)

        # Both caption slots share one width so the value fields stay
        # X-aligned; the placeholder 12 shrinks to the widest caption as
        # actually drawn in open(), once the fonts exist to measure with.
        self._caption_items = [
            Item(Label("Last key:"), size=12, align="center"),
            Item(Label("Focus path:"), size=12, align="center"),
        ]
        inspector = VSplit(
            Item(HSplit(
                self._caption_items[0],
                Item(_value_field(self._last_key_label), weight=1,
                     hints={"surface": "content"}),
                Item(Button("Copy", on_click=self._copy_last_key, variant="secondary"),
                     size="content", align="center"),
                gap=1,
            ), size="content"),
            Item(HSplit(
                self._caption_items[1],
                Item(_value_field(self._focus_path_label), weight=1,
                     hints={"surface": "content"}),
                Item(Button("Copy", on_click=self._copy_focus_path, variant="secondary"),
                     size="content", align="center"),
                gap=1,
            ), size="content"),
            gap=0.3,
        )
        page = VSplit(
            Item(toolbar, size="content"),
            Item(log_pane, weight=1, hints={"surface": "content"}),
            Item(inspector, size="content"),
            gap=0.5,
        )
        self.panel.set_layout(VSplit(Item(LayoutView(page, margin_px=10), weight=1,
                                          hints=WINDOW_SURFACE)))

    # ------------------------------------------------------------------
    # Lifecycle (main() drives the loop)


    # --- the console window: PuiKit's main window ------------------------------
    # PuiKit 1.39 hands it out as Backend.main_window and deprecates the
    # Backend's own show_main_window / is_main_window_visible /
    # is_main_window_active (removed in 2.0); before 1.39 only those exist.

    def show_window(self) -> None:
        """Bring the console window up (the tray's Open Console)."""
        main = getattr(self.backend, "main_window", None)
        if main is not None:
            main.show()
        else:
            self.backend.show_main_window()

    def window_visible(self) -> bool:
        """The console window is shown (True on a PuiKit that cannot say)."""
        main = getattr(self.backend, "main_window", None)
        if main is not None:
            return main.is_visible()
        if hasattr(self.backend, "is_main_window_visible"):
            return self.backend.is_main_window_visible()
        return True

    def window_active(self) -> bool:
        """The console window is shown and taking keys now; a PuiKit without
        window activation answers with visibility."""
        main = getattr(self.backend, "main_window", None)
        if main is not None:
            return main.is_active()
        active = getattr(self.backend, "is_main_window_active", None)
        return active() if active is not None else self.window_visible()
    def open(self) -> None:
        self.backend.open()
        self._apply_theme()
        self._fit_captions()
        # Backfill lines logged before the window existed, then keep pulling.
        for text, level in self._console.lines():
            self._append_line(text, level)
        self._console.pull_lines()  # already shown via lines()
        self.panel.render()
        self.backend.request_animation_ticks(self._on_pump_tick)

    def _fit_captions(self) -> None:
        """Fit the shared caption width to the widest caption as drawn (the
        rects recompute from Item.size on every render, so mutating it here is
        enough); measuring needs fonts, so not before open()."""
        width = max(self.backend.measure_text(item.content.text)
                    for item in self._caption_items)
        for item in self._caption_items:
            item.size = width

    def _apply_theme(self) -> None:
        self.appearance.apply_to_backend(self.backend)
        self.appearance.style_panel(self.panel)

    def set_theme(self, choice: str) -> None:
        """A window already open keeps its look until it closes; the chooser is
        the only one that can be, and it does not stay long."""
        self.appearance.theme_choice = choice
        self._apply_theme()
        self.panel.render()

    def set_font_size(self, choice: str) -> None:
        self.appearance.font_size_choice = choice
        self.backend.set_base_font(self.appearance.base_font())
        self._fit_captions()
        # A line keeps the style it was appended with, so the size reaches the
        # lines already there only by writing them again.
        points = self.appearance.font_points
        self._log_view.style = _log_style(None, points)
        self._log_view.set_lines((text, _log_style(level, points))
                                 for text, level in self._console.lines())
        self._console.pull_lines()  # already shown via lines()
        self.panel.render()

    def run(self) -> None:
        self.backend.run_event_loop(self._on_event)

    def close(self) -> None:
        self.backend.close()

    def quit(self) -> None:
        self.backend.quit()

    # ------------------------------------------------------------------

    def _on_event(self, event) -> None:
        self.panel.dispatch_event(event)
        self.panel.render()

    def _on_pump_tick(self) -> bool:
        """Permanent tick (PuiKit idle pump, ~10 Hz idle): pull new log lines,
        refresh the inspector fields, run the hook health check."""
        changed = False

        # Seen means the console is the window in use - shown *and* active.
        # Merely visible is not enough: an open console covered by other
        # windows has not been read.
        seen_now = self.window_active()
        for text, level in self._console.pull_lines():
            self._append_line(text, level)
            changed = True
            self._unread.line(level, seen_now, time.monotonic())
        if seen_now:
            self._unread.clear()
        if self.state_listeners:
            running = _running_action_names()
            for listener in self.state_listeners:
                try:
                    listener(running, self._unread.count)
                except Exception:
                    logging.getLogger("keyhac.Console").debug(
                        "A console state listener failed.", exc_info=True)

        last_key = self._console.get_text("lastKey")
        if last_key != self._last_key_label.text:
            self._last_key_label.text = last_key
            changed = True
        # A focus path spells out control names, which can hold line breaks.
        focus_path = one_line(self._console.get_text("focusPath"))
        if focus_path != self._focus_path_label.text:
            self._focus_path_label.text = focus_path
            changed = True

        # Polled for the same reason the visibility below is: the endpoint
        # closes on a deadline rather than on an event, and a checkbox still
        # reading "on" over a socket that has shut is the one state this switch
        # must not show.
        if self._keymap._mcp_server_running != self._mcp_checkbox.checked:
            self._mcp_checkbox.checked = self._keymap._mcp_server_running
            changed = True

        now = time.monotonic()
        if now - self._last_health_tick >= _HEALTH_TICK_INTERVAL:
            self._last_health_tick = now
            self._hook.check_health()
            if now - self._last_appearance_poll >= _APPEARANCE_POLL_INTERVAL:
                self._last_appearance_poll = now
                if self.appearance.system_changed(self.backend):
                    self._apply_theme()
                    changed = True
            if self._clipboard_provider is not None and self._clipboard_provider.poll():
                self._clipboard_history.on_clipboard_changed()
            if (self._clipboard_history is not None
                    and now - self._last_clipboard_flush >= 5.0):
                self._last_clipboard_flush = now
                self._clipboard_history.flush()
            # Persist visibility changes as they happen (polled rather than
            # event-driven: PuiKit has no visibility-change callback, and the
            # window is also hidden/shown from outside this class — the close
            # button, the tray menu). Settings.set() no-ops when unchanged.
            if self._settings is not None and self._visibility_api:
                visible = self.window_visible()
                if visible != self._last_visible:
                    self._last_visible = visible
                    self._settings.set("console_visible", visible)

        if changed:
            self.panel.render()
        return True

    def attach_clipboard(self, provider, history) -> None:
        """Drive clipboard monitoring (poll) and debounced persistence from
        the console's pump tick."""
        self._clipboard_provider = provider
        self._clipboard_history = history

    def _append_line(self, text: str, level: int) -> None:
        self._log_view.append(text, style=_log_style(level, self.appearance.font_points))

    # ------------------------------------------------------------------
    # Controls

    def _on_hook_toggle(self, checked: bool) -> None:
        if checked:
            # Re-enabling the hook also reloads the config (keyhac-mac behavior)
            self._keymap.configure()
            if not self._hook.installed:
                try:
                    self._hook.install(self._keymap._on_key_event,
                                       self._keymap._on_hook_restored,
                                       self._keymap._on_mouse_event)
                except Exception as e:
                    logger.error(f"Failed to install the keyboard hook: {e}")
                    self._hook_checkbox.checked = False
        else:
            self._hook.uninstall()

    def mcp_timeout_disabled(self) -> bool:
        """Whether the operator asked for the endpoint to stay on.

        The *preference* persists; the switch it modifies still does not, so a
        restart is still a closed endpoint. That split is the whole design: what
        is remembered is "do not surprise me by closing this", not "leave this
        open".
        """
        return bool(self._settings.get("mcp_no_timeout", False)
                    if self._settings else False)

    def set_mcp_timeout_disabled(self, disabled: bool) -> None:
        """Remember the preference, and apply it to a session already running.

        Applied live rather than at the next tick, because the reason to reach
        for this is usually that a run is going and the hour is nearly up.
        """
        if self._settings:
            self._settings.set("mcp_no_timeout", bool(disabled))
        if self._keymap._mcp_server_running:
            self._keymap._stop_mcp_server()
            self._on_mcp_toggle(True)

    def _on_mcp_toggle(self, checked: bool) -> None:
        # The switch is deliberately not persisted, unlike the console's
        # visibility: remembering it across a restart would be the one way back
        # to an endpoint nobody turned on. The *timeout preference* is
        # remembered, which is a different thing - it decides what happens to a
        # switch the operator has just thrown, not whether it is thrown.
        try:
            if checked:
                no_timeout = self.mcp_timeout_disabled()
                self._keymap._start_mcp_server(
                    timeout=None if no_timeout else _AUTHORING_WINDOW)
                logger.info(
                    "MCP server enabled with no timeout - it stays on until "
                    "you turn it off or quit Keyhac."
                    if no_timeout else
                    f"MCP server enabled for {_AUTHORING_WINDOW // 60} minutes.")
            else:
                self._keymap._stop_mcp_server()
                logger.info("MCP server disabled.")
        except Exception as e:
            logger.error(f"Could not {'start' if checked else 'stop'} "
                         f"the MCP server: {e}")
            self._mcp_checkbox.checked = self._keymap._mcp_server_running

    def _on_level_change(self, index: int, name: str) -> None:
        self._console.log_level = _LEVELS[index][1]
        logger.info(f"Log level: {name}")

    def _copy_last_key(self) -> None:
        self.panel.set_clipboard(self._last_key_label.text)

    def _copy_focus_path(self) -> None:
        self.panel.set_clipboard(self._focus_path_label.text)
