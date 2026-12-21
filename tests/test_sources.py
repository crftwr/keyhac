"""Sources as values, and one window over several of them (discussion #112).

The hotkey is the scarce resource: an action class per kind of row means a key
per kind of row. These cover the shape that lets several kinds share one key -
and the routing that has to come with it, since Enter then means whatever the
chosen row's source says it means.
"""

import time

import json
import os
import sys

import pytest

from tests.test_chooser import keyhac_engine, ui_backend  # noqa: F401

from keyhac.core.candidate import Candidate
from keyhac.core.source import CallableSource, CandidateSource, as_source


class _Fruit(CandidateSource):
    name = "Fruit"

    def __init__(self):
        self.chosen = []

    def candidates(self):
        return [Candidate(display="apple"), Candidate(display="apricot")]

    def on_chosen(self, candidate, modifier_flags):
        self.chosen.append((candidate.display, modifier_flags))


class _Tool(CandidateSource):
    name = "Tool"

    def __init__(self):
        self.chosen = []

    def candidates(self):
        return [Candidate(display="hammer")]

    def on_chosen(self, candidate, modifier_flags):
        self.chosen.append(candidate.display)


class TestSource:

    def test_choosing_routes_to_the_source(self):
        source = _Fruit()
        source.choose(source.candidates()[0], 4)
        assert source.chosen == [("apple", 4)]

    def test_a_candidate_can_override_the_source(self):
        """The unified window needs this: rows from several sources sit in
        one list and Enter has to mean whatever *that* row means."""
        source = _Fruit()
        seen = []
        source.choose(Candidate(display="odd", action=seen.append), 1)
        assert seen == [1] and source.chosen == []

    def test_a_bare_callable_is_a_source(self):
        seen = []
        source = CallableSource(lambda: [Candidate(display="x")], "Things",
                                on_chosen=lambda c, m: seen.append(c.display))
        assert [c.display for c in source.candidates()] == ["x"]
        source.choose(source.candidates()[0], 0)
        assert seen == ["x"]

    def test_a_callable_may_yield_the_old_tuples(self):
        source = CallableSource(lambda: [("*", "alpha", 1)])
        candidate = source.candidates()[0]
        assert (candidate.icon, candidate.display) == ("*", "alpha")
        assert candidate.payload == ("*", "alpha", 1)

    def test_as_source_passes_a_source_through(self):
        source = _Fruit()
        assert as_source(source) is source
        assert isinstance(as_source(lambda: []), CandidateSource)


class TestShowCandidates:

    @pytest.fixture
    def ui(self, ui_backend):
        return ui_backend

    def _open(self, sources, **kwargs):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(sources, **kwargs)
        action()
        assert ChooserAction._open is not None
        return action, ChooserAction._open[1]

    def test_one_window_over_several_sources(self, ui):
        fruit, tool = _Fruit(), _Tool()
        _action, chooser = self._open([fruit, tool])
        assert [c.display for c in chooser._filtered] == [
            "apple", "apricot", "hammer"]

    def test_enter_routes_to_the_row_s_own_source(self, ui):
        fruit, tool = _Fruit(), _Tool()
        _action, chooser = self._open([fruit, tool])
        chooser._finish(chooser._filtered[2], 0)      # the Tool row
        assert tool.chosen == ["hammer"] and fruit.chosen == []

    def test_each_row_is_badged_with_its_source(self, ui):
        _action, chooser = self._open([_Fruit(), _Tool()])
        assert chooser._rows() == [("apple", "Fruit"), ("apricot", "Fruit"),
                                   ("hammer", "Tool")]

    def test_the_badge_is_drawn(self, ui):
        _action, chooser = self._open([_Fruit(), _Tool()])
        rows = ["".join(r) for r in chooser.window.snapshot()]
        assert any("apple" in r and "Fruit" in r for r in rows), rows

    def test_a_single_source_is_not_badged(self, ui):
        """With one source every row would carry the same word."""
        _action, chooser = self._open(_Fruit())
        assert chooser._badge_of is None

    def test_filtering_spans_the_sources(self, ui):
        _action, chooser = self._open([_Fruit(), _Tool()])
        chooser._on_filter_change("a")
        assert [c.display for c in chooser._filtered] == [
            "apple", "apricot", "hammer"]     # "hammer" has an 'a' too
        chooser._on_filter_change("ap")
        assert [c.display for c in chooser._filtered] == ["apple", "apricot"]

    def test_a_bare_callable_needs_no_source_class(self, ui):
        seen = []
        _action, chooser = self._open(
            lambda: [Candidate(display="branch-1")],
            on_chosen=lambda c, m: seen.append(c.display))
        chooser._finish(chooser._filtered[0], 0)
        assert seen == ["branch-1"]


class TestClipboardPresets:
    """The shipped actions are presets over the same sources - the proof the
    shape fits code that already existed."""

    def test_history_preset_wraps_the_source(self, ui_backend):
        from keyhac.actions import ShowClipboardHistory
        from keyhac.core.sources import ClipboardHistorySource
        sources = ShowClipboardHistory().sources()
        assert len(sources) == 1
        assert isinstance(sources[0], ClipboardHistorySource)

    def test_snippets_preset_keeps_its_argument(self, ui_backend):
        from keyhac.actions import ShowClipboardSnippets
        action = ShowClipboardSnippets([("📧", "me@example.com")])
        assert [c.display for c in action.sources()[0].candidates()] == [
            "me@example.com"]

    def test_a_snippet_callable_is_invoked_on_choosing(self, ui_backend,
                                                       monkeypatch):
        from keyhac.core import sources as src
        pasted = []
        monkeypatch.setattr(src._PastingSource, "paste",
                            lambda self, text, mod: pasted.append(text))
        source = src.SnippetsSource([("🕒", "Date", lambda: "2026-08-26")])
        source.choose(source.candidates()[0], 0)
        assert pasted == ["2026-08-26"]

    def test_a_snippet_callable_returning_none_pastes_nothing(
            self, ui_backend, monkeypatch):
        from keyhac.core import sources as src
        pasted = []
        monkeypatch.setattr(src._PastingSource, "paste",
                            lambda self, text, mod: pasted.append(text))
        source = src.SnippetsSource([("🕒", "Nothing", lambda: None)])
        source.choose(source.candidates()[0], 0)
        assert pasted == []

    def test_the_stock_converters_convert(self):
        """Every one of these is named in the shipped config.py, so a tool
        that raises is a shipped key that does nothing - which is how
        `quote` lost its `quote_mark` and stayed broken."""
        from keyhac.actions import ShowClipboardTools as T
        assert T.to_plain("a\nb") == "a\nb"
        assert T.quote("a\nb") == "> a\n> b"
        assert T.unindent("    a\n    b\n") == "a\nb\n"
        assert T.to_half_width("ＡＢ　１") == "AB 1"
        assert T.to_full_width("AB 1") == "ＡＢ　１"

    def test_a_tool_converts_the_clipboard_and_pastes_it(self, keyhac_engine,
                                                         ui_backend, tmp_path,
                                                         monkeypatch):
        from keyhac.actions import ShowClipboardTools
        from keyhac.core import sources as src
        from keyhac.core.clipboard_history import ClipboardHistory

        class _Board:
            text = None

            def get_text(self):
                return self.text

            def set_text(self, s):
                self.text = s

        pasted = []
        monkeypatch.setattr(src._PastingSource, "paste",
                            lambda self, text, mod: pasted.append(text))
        keymap = keyhac_engine.keymap
        keymap._clipboard_history = ClipboardHistory(
            _Board(), str(tmp_path / "clipboard.json"))
        keymap.clipboard_history.set_current("one\ntwo")
        source = ShowClipboardTools(
            [("🔄", "Quote", ShowClipboardTools.quote)]).sources()[0]
        source.choose(source.candidates()[0], 0)
        assert pasted == ["> one\n> two"]


class TestPages:
    """Left and Right move between pages, and the query comes with you.

    Pages are a *row, not a ring*: three of them with the common one in the
    middle puts everything one keystroke away, and an edge that stops is what
    makes them a place you point at rather than a cycle you count around.
    Narrowing to one kind of row is not a page's job - that is `@`."""

    def _open(self, pages):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(pages)
        action()
        assert ChooserAction._open is not None
        return action, ChooserAction._open[1]

    def _pages(self):
        from keyhac.core.source import ChooserPage
        self.fruit, self.tool = _Fruit(), _Tool()
        return [ChooserPage("Fruit only", [self.fruit]),
                ChooserPage("All", [self.fruit, self.tool]),
                ChooserPage("Tools only", [self.tool])]

    def _arrow(self, chooser, key):
        from puikit.event import Event, EventType
        chooser._on_event(Event(type=EventType.KEY, key=key))

    def _type(self, chooser, text):
        from puikit.event import Event, EventType
        for ch in text:
            chooser._on_event(Event(type=EventType.KEY,
                                    key=" " if ch == " " else ch, char=ch))

    def test_it_opens_in_the_middle(self, ui_backend):
        """Where the page you reach for most belongs, so it costs nothing to
        reach and both neighbours cost one."""
        _action, chooser = self._open(self._pages())
        assert chooser._page_index == 1
        assert chooser._page_label.text() == "‹ All ›"

    def test_two_pages_open_on_the_first(self, ui_backend):
        """There is no middle of two, and opening on the second reads as the
        window opening on the wrong one."""
        from keyhac.core.source import ChooserPage
        fruit, tool = _Fruit(), _Tool()
        _action, chooser = self._open([ChooserPage("Fruit", [fruit]),
                                       ChooserPage("Tools", [tool])])
        assert chooser._page_index == 0

    def test_right_and_left_move_one_page(self, ui_backend):
        _action, chooser = self._open(self._pages())
        self._arrow(chooser, "right")
        assert [c.display for c in chooser._filtered] == ["hammer"]
        self._arrow(chooser, "left")
        assert [c.display for c in chooser._filtered] == [
            "apple", "apricot", "hammer"]
        self._arrow(chooser, "left")
        assert [c.display for c in chooser._filtered] == ["apple", "apricot"]

    def test_the_ends_stop(self, ui_backend):
        """A ring brings back "which way is shorter", which is the question
        this arrangement exists to retire."""
        _action, chooser = self._open(self._pages())
        for _ in range(5):
            self._arrow(chooser, "left")
        assert chooser._page_index == 0, "it wrapped"
        for _ in range(5):
            self._arrow(chooser, "right")
        assert chooser._page_index == 2, "it wrapped"

    def test_the_query_comes_with_you(self, ui_backend):
        """Look for the same thing elsewhere without retyping it. Typed for
        real: setting the filter directly would leave the field empty and the
        assertion would pass on nothing."""
        _action, chooser = self._open(self._pages())
        self._type(chooser, "app")
        assert [c.display for c in chooser._filtered] == ["apple"]
        self._arrow(chooser, "left")
        assert chooser._edit.text == "app", "the query was left behind"
        assert [c.display for c in chooser._filtered] == ["apple"], \
            "it came with, and still filters the new page"

    def test_the_arrows_are_not_the_carets_any_more(self, ui_backend):
        """In a field being searched with, people fix a query by erasing back
        to the mistake rather than by walking into it - so the pages get
        Left and Right, and Backspace stays where it was."""
        _action, chooser = self._open(self._pages())
        self._type(chooser, "ap")
        self._arrow(chooser, "left")
        assert chooser._edit.cursor == 2, "the caret moved"

    def test_the_current_page_is_named_on_screen(self, ui_backend):
        _action, chooser = self._open(self._pages())
        assert chooser._page_label.text() == "‹ All ›"
        self._arrow(chooser, "left")
        assert chooser._page_label.text() == "‹ Fruit only ›"
        rows = ["".join(r) for r in chooser.window.snapshot()]
        assert any("Fruit only" in r for r in rows), rows

    def test_switching_re_proposes_nothing(self, ui_backend):
        from puikit.event import Event, EventType
        _action, chooser = self._open(self._pages())
        chooser._on_event(Event(type=EventType.KEY, key="down"))
        assert chooser.in_list
        self._arrow(chooser, "right")
        assert not chooser.in_list, "the rows are different ones now"

    def test_choosing_still_routes_to_the_right_source(self, ui_backend):
        _action, chooser = self._open(self._pages())
        self._arrow(chooser, "right")
        self._arrow(chooser, "right")
        chooser._finish(chooser._filtered[0], 0)
        assert self.tool.chosen == ["hammer"] and self.fruit.chosen == []

    def test_reopening_starts_in_the_middle_again(self, ui_backend):
        """A window that reopened wherever it was last left would make the
        same key mean different things on different presses."""
        action, chooser = self._open(self._pages())
        self._arrow(chooser, "right")
        assert chooser._page_index == 2
        action()                               # toggles closed
        action()                               # and open again
        from keyhac.actions import ChooserAction
        assert ChooserAction._open[1]._page_index == 1

    def test_no_left_arrow_at_the_left_end(self, ui_backend):
        """A chevron where the pages stop would offer a move that does not
        happen, and the row's whole job is to say where you are in it."""
        _action, chooser = self._open(self._pages())
        self._arrow(chooser, "left")
        chooser.panel.render()
        rows = ["".join(r) for r in chooser.window.snapshot()]
        line = next(r for r in rows if "Fruit only" in r)
        assert "\u2039" not in line, line
        assert "\u203a" in line, "the way forward is still offered"

    def test_no_right_arrow_at_the_right_end(self, ui_backend):
        _action, chooser = self._open(self._pages())
        self._arrow(chooser, "right")
        chooser.panel.render()
        rows = ["".join(r) for r in chooser.window.snapshot()]
        line = next(r for r in rows if "Tools only" in r)
        assert "\u203a" not in line, line
        assert "\u2039" in line

    def test_both_arrows_in_the_middle(self, ui_backend):
        _action, chooser = self._open(self._pages())
        chooser.panel.render()
        rows = ["".join(r) for r in chooser.window.snapshot()]
        line = next(r for r in rows if "All" in r)
        assert "\u2039" in line and "\u203a" in line, line

    def test_the_name_does_not_move_when_an_arrow_goes(self, ui_backend):
        """The blanked arrow keeps its width. Dropping it would narrow the
        widget, the field beside it would grow into what it gave up, and the
        name would jump sideways every time you reached an edge."""
        _action, chooser = self._open(self._pages())
        chooser.panel.render()
        middle = next(r for r in ["".join(x) for x in chooser.window.snapshot()]
                      if "All" in r).index("All")
        self._arrow(chooser, "left")
        chooser.panel.render()
        end = next(r for r in ["".join(x) for x in chooser.window.snapshot()]
                   if "Fruit only" in r).index("Fruit only")
        assert end + len("Fruit only") == middle + len("All"), \
            "the switcher changed width"

    def test_a_click_on_a_blank_half_does_nothing(self, ui_backend):
        from puikit.event import Event, EventType
        _action, chooser = self._open(self._pages())
        self._arrow(chooser, "left")
        chooser.panel.render()
        chooser._page_label.handle_event(
            Event(type=EventType.MOUSE_CLICK, x=0, y=0, button="left"))
        assert chooser._page_index == 0

    def test_one_page_shows_no_switcher(self, ui_backend):
        _action, chooser = self._open([_Fruit(), _Tool()])
        assert chooser._pages == []
        assert chooser._page_label.text() == ""

    def test_the_arrows_are_clickable(self, ui_backend):
        """The pointer is sometimes already in hand. A click reaches the
        popup (overlay_input="mouse" on macOS, WS_EX_NOACTIVATE on Windows)
        without the application underneath losing anything."""
        from puikit.event import Event, EventType
        _action, chooser = self._open(self._pages())
        switcher = chooser._page_label
        chooser.panel.render()                 # the widget learns its width
        width = switcher._width
        assert width > 0

        switcher.handle_event(Event(type=EventType.MOUSE_CLICK,
                                    x=width - 1, y=0, button="left"))
        assert chooser._page_index == 2, "the right arrow moves forward"

        switcher.handle_event(Event(type=EventType.MOUSE_CLICK,
                                    x=0, y=0, button="left"))
        assert chooser._page_index == 1, "the left arrow moves back"

    def test_clicking_the_switcher_keeps_the_query(self, ui_backend):
        from puikit.event import Event, EventType
        _action, chooser = self._open(self._pages())
        chooser._on_event(Event(type=EventType.KEY, key="a", char="a"))
        chooser.panel.render()
        chooser._page_label.handle_event(
            Event(type=EventType.MOUSE_CLICK,
                  x=chooser._page_label._width - 1, y=0, button="left"))
        assert chooser._edit.text == "a", "the query went with the click"
        assert chooser._page_index == 2

    def test_the_switcher_does_not_take_the_focus(self, ui_backend):
        """Clicking it must not pull the focus out of the filter field."""
        assert not getattr(
            __import__("keyhac.ui.page_switcher", fromlist=["PageSwitcher"])
            .PageSwitcher, "focusable", False)

    def test_a_click_routes_through_the_window(self, ui_backend):
        """Not just the widget in isolation: the search row has to place it
        where a click can find it."""
        from puikit.event import Event, EventType
        _action, chooser = self._open(self._pages())
        chooser.panel.render()
        rows = ["".join(r) for r in chooser.window.snapshot()]
        # The `›` glyph, so the click lands on the forward half - at the
        # first page the backward half is clamped and would prove nothing.
        line = next(i for i, r in enumerate(rows) if "\u203a" in r)
        column = rows[line].index("\u203a")
        chooser._on_event(Event(type=EventType.MOUSE_DOWN, x=column, y=line,
                                button="left"))
        chooser._on_event(Event(type=EventType.MOUSE_UP, x=column, y=line,
                                button="left"))
        assert chooser._page_index != 1, "the click never reached the switcher"

class TestNarrowingToOneSource:
    """`@Name` narrows to one source *inside* the page you are on.

    A page is a set of sources; `@` names one of them, which is a different
    level and a different key. And it narrows by the name already shown
    beside every row, so there is nothing hidden to discover and nothing to
    memorise."""

    def _open(self):
        from keyhac.actions import ChooserAction, ShowCandidates
        from keyhac.core.source import ChooserPage
        self.fruit, self.tool = _Fruit(), _Tool()
        action = ShowCandidates([ChooserPage("All", [self.fruit, self.tool]),
                                 ChooserPage("Fruit only", [self.fruit])])
        action()
        return action, ChooserAction._open[1]

    def _type(self, chooser, text):
        from puikit.event import Event, EventType
        for ch in text:
            chooser._on_event(Event(type=EventType.KEY,
                                    key=" " if ch == " " else ch, char=ch))

    def _tab(self, chooser):
        from puikit.event import Event, EventType
        chooser._on_event(Event(type=EventType.KEY, key="tab"))

    def test_it_narrows_to_the_named_source(self, ui_backend):
        _action, chooser = self._open()
        assert [c.display for c in chooser._filtered] == [
            "apple", "apricot", "hammer"]
        self._type(chooser, "@Tool")
        assert [c.display for c in chooser._filtered] == ["hammer"]

    def test_a_prefix_is_enough(self, ui_backend):
        _action, chooser = self._open()
        self._type(chooser, "@fr")
        assert [c.display for c in chooser._filtered] == ["apple", "apricot"]

    def test_the_rest_of_the_query_still_filters(self, ui_backend):
        _action, chooser = self._open()
        self._type(chooser, "@fruit apr")
        assert [c.display for c in chooser._filtered] == ["apricot"]

    def test_the_sigil_is_not_searched_for(self, ui_backend):
        """`@Tool` must not be matched against the rows as text, or it would
        find nothing and mean nothing."""
        _action, chooser = self._open()
        self._type(chooser, "@Tool")
        assert chooser._filtered, "the sigil leaked into the query"

    def test_a_source_not_on_this_page_simply_matches_nothing(self, ui_backend):
        """And that is visible rather than surprising: the badges say what
        there is, so an empty list explains itself."""
        _action, chooser = self._open()
        from puikit.event import Event, EventType
        chooser._on_event(Event(type=EventType.KEY, key="right"))
        assert chooser._page_index == 1
        self._type(chooser, "@Tool")
        assert chooser._filtered == []

    def test_tab_extends_as_far_as_it_is_sure(self, ui_backend):
        _action, chooser = self._open()
        self._type(chooser, "@to")
        self._tab(chooser)
        assert chooser._edit.text == "@Tool "

    def test_a_finished_name_gets_a_space_to_type_on_from(self, ui_backend):
        """One name left means the token is done, so the search terms follow
        immediately - without a space the user has to reach for first."""
        _action, chooser = self._open()
        self._type(chooser, "@to")
        self._tab(chooser)
        self._type(chooser, "ham")
        assert chooser._edit.text == "@Tool ham"
        assert [c.display for c in chooser._filtered] == ["hammer"]

    def test_the_space_is_not_doubled(self, ui_backend):
        """Tab on a token that already has the rest of the query after it
        completes the name and stops there - the space it would have added
        is the one already in the field."""
        _action, chooser = self._open()
        self._type(chooser, "@to apr")
        chooser._edit.cursor = 3        # back inside the `@to` token
        self._tab(chooser)
        assert chooser._edit.text == "@Tool apr"
        assert chooser._edit.cursor == 5

    def test_tab_stops_at_the_common_prefix(self, ui_backend):
        from keyhac.actions import ChooserAction, ShowCandidates
        from keyhac.core.source import ChooserPage, CallableSource
        one = CallableSource(lambda: [Candidate(display="x")], "Toolbox")
        two = CallableSource(lambda: [Candidate(display="y")], "Toolkit")
        action = ShowCandidates([ChooserPage("All", [one, two])])
        action()
        chooser = ChooserAction._open[1]
        self._type(chooser, "@too")
        self._tab(chooser)
        assert chooser._edit.text == "@Tool", chooser._edit.text

    def test_tab_opens_no_list(self, ui_backend):
        """The names are already on screen beside every row. A list would
        show what the user is looking at, and cover it to do so."""
        _action, chooser = self._open()
        self._type(chooser, "@")
        self._tab(chooser)
        rows = ["".join(r) for r in chooser.window.snapshot()]
        assert any("apple" in r for r in rows), rows

    def test_tab_does_nothing_to_a_bare_word(self, ui_backend):
        """The surprise this replaced: `act` used to switch page on Tab, with
        nothing on screen predicting it. Without a sigil there is now no
        second reading of what was typed, so nothing to be surprised by."""
        _action, chooser = self._open()
        self._type(chooser, "app")
        self._tab(chooser)
        assert chooser._edit.text == "app"
        assert chooser._page_index == 0

    def test_the_query_keeps_the_sigil_as_ordinary_text(self, ui_backend):
        """It stays in the field rather than becoming a chip, so Backspace
        edits it like anything else."""
        from puikit.event import Event, EventType
        _action, chooser = self._open()
        self._type(chooser, "@Tool")
        chooser._on_event(Event(type=EventType.KEY, key="backspace"))
        assert chooser._edit.text == "@Too"
        assert [c.display for c in chooser._filtered] == ["hammer"]



class _FakeMenuElement:
    """A menu tree in the shape both platforms expose: a bar of items, each
    opening a menu of items, some of which open another."""

    def __init__(self, role, name="", kids=(), enabled=True, shortcut=None):
        self._role = role
        self._name = name
        self._kids = list(kids)
        self._enabled = enabled
        self._shortcut = shortcut or {}
        self.pressed = []

    def describe(self):
        return {"role": self._role, "name": self._name}

    def children(self):
        return self._kids

    def get_attribute_value(self, name):
        if name in ("AXEnabled", "IsEnabled"):
            return self._enabled
        return self._shortcut.get(name)

    def perform_action(self, name):
        self.pressed.append(name)
        return name == "AXPress"


def _menu(*kids):
    return _FakeMenuElement("AXMenu", kids=kids)


def _item(name, kids=(), **kw):
    return _FakeMenuElement("AXMenuItem", name, kids=kids, **kw)


class TestMenuItemsSource:
    """Every command in the front application's menus, flattened."""

    def _bar(self):
        self.save_as = _item("Save As…", shortcut={
            "AXMenuItemCmdChar": "S", "AXMenuItemCmdModifiers": 1})
        return _FakeMenuElement("AXMenuBar", kids=[
            _FakeMenuElement("AXMenuBarItem", "File", kids=[_menu(
                _item("New", shortcut={"AXMenuItemCmdChar": "N",
                                       "AXMenuItemCmdModifiers": 0}),
                _item("Export", kids=[_menu(self.save_as,
                                            _item("As PDF…"))]),
                _item("Print", enabled=False),
            )]),
            _FakeMenuElement("AXMenuBarItem", "Edit", kids=[_menu(
                _item("Undo"),
            )]),
        ])

    def _rows(self):
        from keyhac.core.sources import _walk_menu
        return list(_walk_menu(self._bar(), (), 0))

    def test_only_leaves_are_offered(self):
        """A row that merely opens another menu is not a command, and a list
        of them would be a worse menu bar rather than a better one."""
        displays = [c.display for c in self._rows()]
        assert "File › Export" not in displays
        assert "File › Export › As PDF…" in displays

    def test_a_row_reads_as_the_path_to_it(self):
        assert "File › Export › Save As…" in [c.display for c in self._rows()]

    def test_a_disabled_item_is_skipped(self):
        assert "File › Print" not in [c.display for c in self._rows()]

    def test_every_menu_is_walked(self):
        assert "Edit › Undo" in [c.display for c in self._rows()]

    def test_the_shortcut_travels_with_the_row(self):
        by_name = {c.display: c for c in self._rows()}
        assert by_name["File › New"].extras["shortcut"] == "Cmd-N"
        assert by_name["File › Export › Save As…"].extras["shortcut"] == \
            "Cmd-Shift-S"

    def test_an_item_without_a_shortcut_says_so(self):
        by_name = {c.display: c for c in self._rows()}
        assert by_name["File › Export › As PDF…"].extras["shortcut"] == ""

    def test_the_modifier_mask_clears_command_rather_than_setting_it(self):
        """0x08 is *not Command* - read off real menus, because a plain Cmd-D
        reports 0 and Ctrl-Tab reports 0x08 | 0x04."""
        from keyhac.core.sources import _menu_shortcut
        item = _FakeMenuElement("AXMenuItem", "x", shortcut={
            "AXMenuItemCmdChar": "T", "AXMenuItemCmdModifiers": 0x08 | 0x04})
        assert _menu_shortcut(item) == "Ctrl-T"

    def test_fn_is_the_high_bit(self):
        from keyhac.core.sources import _menu_shortcut
        item = _FakeMenuElement("AXMenuItem", "x", shortcut={
            "AXMenuItemCmdChar": "F", "AXMenuItemCmdModifiers": 0x18})
        assert _menu_shortcut(item) == "Fn-F"

    def test_a_glyph_key_is_named_from_its_virtual_key(self):
        """Home reports a private-use character that would print as a box,
        but also a vk - and that goes through Keyhac's own name table, so it
        reads the way a key table would spell it."""
        from keyhac.core.vk import init_key_names
        from keyhac.core.sources import _menu_shortcut
        init_key_names("mac")
        item = _FakeMenuElement("AXMenuItem", "x", shortcut={
            "AXMenuItemCmdChar": "", "AXMenuItemCmdVirtualKey": 115,
            "AXMenuItemCmdModifiers": 0})
        assert _menu_shortcut(item) == "Cmd-Home"

    def test_choosing_presses_the_item(self):
        from keyhac.core.sources import MenuItemsSource
        rows = self._rows()
        row = next(c for c in rows if c.display.endswith("Save As…"))
        MenuItemsSource().on_chosen(row, 0)
        assert row.payload.pressed == ["AXPress"]

    def test_the_shortcut_is_the_badge_when_it_is_the_only_source(self):
        from keyhac.core.sources import MenuItemsSource
        row = self._rows()[0]
        assert MenuItemsSource().badge(row) == row.extras["shortcut"]

    def test_a_recursive_menu_does_not_hang_the_walk(self):
        from keyhac.core.sources import _walk_menu
        menu = _menu()
        loop = _item("Loop", kids=[menu])
        menu._kids.append(loop)
        assert list(_walk_menu(
            _FakeMenuElement("AXMenuBar", kids=[loop]), (), 0)) == []

    def test_the_menu_bar_is_read_from_the_front_window_not_the_focus(self):
        """The second time this trap has bitten. A `Focus` mixes its sources -
        its window title comes from the AX-focused application, which the
        popup itself can become - and reading the menu bar from there gets
        Keyhac's, which as an accessory app has none. The symptom was a page
        that came up empty."""
        import keyhac.core.sources as src

        class _Win:
            element = _FakeMenuElement("AXWindow")

        _Win.element.menu_bar = lambda: _FakeMenuElement("AXMenuBar", kids=[
            _FakeMenuElement("AXMenuBarItem", "File",
                             kids=[_menu(_item("New"))])])

        class _Keymap:
            focus = None                      # the route that used to be used
            get_active_window = staticmethod(lambda: _Win())

        original = src.Keymap.get_instance
        src.Keymap.get_instance = staticmethod(lambda: _Keymap())
        try:
            rows = list(src.MenuItemsSource().candidates())
        finally:
            src.Keymap.get_instance = original
        assert [c.display for c in rows] == ["File › New"]

    def test_the_menu_bar_comes_from_element_and_not_from_native(self):
        """`native` is *the platform's own object*: an AX element on macOS,
        but the HWND wrapper on Windows, which has no menu bar to find. That
        is why the Menu page came up empty on Windows while the same code
        worked on macOS - the tests faked the macOS shape too. `element` is
        the documented bridge from a window to element introspection, and it
        answers an element on both."""
        import keyhac.core.sources as src

        bar = _FakeMenuElement("MenuBar", kids=[
            _FakeMenuElement("MenuItem", "File", kids=[
                _FakeMenuElement("Menu", kids=[
                    _FakeMenuElement("MenuItem", "New")])])])

        class _Win:  # the Windows shape: native is the window itself
            def __init__(self):
                self.element = _FakeMenuElement("Window")
                self.element.menu_bar = lambda: bar

            @property
            def native(self):
                return self

        class _Keymap:
            get_active_window = staticmethod(_Win)

        original = src.Keymap.get_instance
        src.Keymap.get_instance = staticmethod(lambda: _Keymap())
        try:
            rows = list(src.MenuItemsSource().candidates())
        finally:
            src.Keymap.get_instance = original
        assert [c.display for c in rows] == ["File › New"]

    def test_no_front_window_is_an_empty_list_not_a_crash(self):
        import keyhac.core.sources as src

        class _Keymap:
            get_active_window = staticmethod(lambda: None)

        original = src.Keymap.get_instance
        src.Keymap.get_instance = staticmethod(lambda: _Keymap())
        try:
            assert list(src.MenuItemsSource().candidates()) == []
        finally:
            src.Keymap.get_instance = original


class TestKeyBindingsSource:
    """The one source nothing outside Keyhac can offer: the engine's own
    tables, resolved the way the hook resolves them."""

    def _keymap(self, engine, configure):
        fixture = engine(configure)
        fixture.keymap._check_focus_change()
        return fixture.keymap

    def _rows(self, engine, configure):
        from keyhac.core.sources import KeyBindingsSource
        self._keymap(engine, configure)
        return KeyBindingsSource().candidates()

    def test_it_reads_the_table_the_hook_resolves(self, engine):
        """Not a second walk of the configuration - the engine's own merged
        table, so the two cannot drift."""
        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            table["Fn-V"] = "Down"

        rows = self._rows(engine, configure)
        assert [(c.display, c.extras["keys"]) for c in rows] == [
            ("Down", "Fn-V")]

    def test_a_table_that_does_not_apply_here_is_absent(self, engine):
        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-V"] = "Down"
            keymap.define_keytable(focus_path_pattern="/nowhere/*")["Fn-W"] = "Up"

        assert [c.extras["keys"] for c in self._rows(engine, configure)] == [
            "Fn-V"]

    def test_a_multi_stroke_prefix_is_expanded_to_its_leaves(self, engine):
        """`Fn-X › A` is the sequence you would type, and those are exactly
        the bindings nobody remembers."""
        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            sub = keymap.define_keytable(name="sub")
            table["Fn-X"] = sub
            sub["A"] = "Home"
            sub["B"] = "End"

        rows = self._rows(engine, configure)
        assert sorted(c.extras["keys"] for c in rows) == ["Fn-X › A",
                                                          "Fn-X › B"]

    def test_the_prefix_itself_is_not_a_row(self, engine):
        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            sub = keymap.define_keytable(name="sub")
            table["Fn-X"] = sub
            sub["A"] = "Home"

        assert "Fn-X" not in [c.extras["keys"] for c in
                              self._rows(engine, configure)]

    def test_a_key_down_loses_its_prefix_but_a_one_shot_keeps_it(self, engine):
        """`D-` is noise in a list where almost everything is a key down;
        `O-` is the unusual thing about the binding."""
        def configure(keymap):
            keymap.define_modifier("RCmd", "User0")
            table = keymap.define_keytable(focus_path_pattern="*")
            table["Fn-V"] = "Down"
            table["O-RCmd"] = "Kana"

        keys = sorted(c.extras["keys"] for c in self._rows(engine, configure))
        assert keys == ["Fn-V", "O-RCmd"]

    def test_what_a_binding_does_reads_in_one_line(self, engine):
        def named():
            pass

        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            table["Fn-A"] = "Home", "Shift-End"
            table["Fn-B"] = named

        by_keys = {c.extras["keys"]: c.display
                   for c in self._rows(engine, configure)}
        assert by_keys["Fn-A"] == "Home Shift-End"
        assert by_keys["Fn-B"] == "named()"

    def test_the_keys_are_searchable_too(self, engine):
        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-V"] = "Down"

        row = self._rows(engine, configure)[0]
        assert "Fn-V" in row.match_text and "Down" in row.match_text

    def test_the_keys_are_the_badge(self, engine):
        from keyhac.core.sources import KeyBindingsSource

        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-V"] = "Down"

        row = self._rows(engine, configure)[0]
        assert KeyBindingsSource().badge(row) == "Fn-V"

    def test_choosing_runs_a_callable_binding(self, engine):
        from keyhac.core.sources import KeyBindingsSource
        called = []

        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-V"] = \
                lambda: called.append(1)

        row = self._rows(engine, configure)[0]
        KeyBindingsSource().on_chosen(row, 0)
        assert called == [1]

    def test_choosing_sends_a_key_output_binding(self, engine):
        """A binding you can run from a list is one that does not need a key
        of its own, which is the whole point."""
        from keyhac.core.sources import KeyBindingsSource

        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-V"] = "Down"

        fixture = engine(configure)
        fixture.keymap._check_focus_change()
        row = KeyBindingsSource().candidates()[0]
        fixture.hook.sent.clear()
        KeyBindingsSource().on_chosen(row, 0)
        assert "D-Down" in fixture.sent_names()

    def test_a_recursive_prefix_does_not_hang_the_walk(self, engine):
        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            loop = keymap.define_keytable(name="loop")
            table["Fn-X"] = loop
            loop["A"] = loop

        assert self._rows(engine, configure) == []

    def test_a_built_in_action_reads_as_its_name(self, engine):
        """The replay actions had no __repr__ and came out as
        `<keyhac.core.action.ToggleRecordingKeys object at 0x...>`."""
        from keyhac.core.action import ToggleRecordingKeys, PlaybackRecordedKeys

        def configure(keymap):
            table = keymap.define_keytable(focus_path_pattern="*")
            table["Fn-R"] = ToggleRecordingKeys()
            table["Fn-T"] = PlaybackRecordedKeys()

        assert sorted(c.display for c in self._rows(engine, configure)) == [
            "PlaybackRecordedKeys()", "ToggleRecordingKeys()"]

    def test_an_operators_own_class_reads_as_its_name_too(self, engine):
        """The built-ins can be given a __repr__; an operator's class often
        will not have one, and the default repr reads as a failure."""
        from keyhac.core.action import ThreadedAction

        class MyOwn(ThreadedAction):
            def run(self):
                pass

            def finished(self, result):
                pass

        def configure(keymap):
            keymap.define_keytable(focus_path_pattern="*")["Fn-M"] = MyOwn()

        assert [c.display for c in self._rows(engine, configure)] == ["MyOwn()"]

    def test_a_real_repr_still_wins(self, engine):
        def configure(keymap):
            from keyhac.actions import DateTimeSnippet
            keymap.define_keytable(focus_path_pattern="*")["Fn-D"] = \
                DateTimeSnippet("%Y-%m-%d")

        assert [c.display for c in self._rows(engine, configure)] == [
            "DateTimeSnippet('%Y-%m-%d')"]


class TestCandidateRowLayout:
    """The row widget's own geometry. `ListView` hands a row `ctx.width - 1`
    when a scrollbar is showing, so the row's right edge *is* the scrollbar's
    left edge and anything drawn flush there touches it."""

    def _render(self, width=46, rows=12):
        from puikit import Panel
        from puikit.backends.memory_backend import MemoryBackend
        from puikit.widgets.list import ListView
        from keyhac.ui.candidate_row import CandidateRow

        backend = MemoryBackend(width, 5)
        backend.open()
        items = [(f"entry number {i}", "Clipboard") for i in range(rows)]
        lst = ListView(items, row_factory=lambda r: CandidateRow(*r),
                       allow_no_selection=True)
        panel = Panel(backend)
        panel.add(lst, 0, 0, width, 4)
        panel.render()
        return ["".join(row) for row in backend.snapshot()]

    def test_the_badge_does_not_touch_the_scrollbar(self):
        lines = self._render()
        assert any("▅" in line for line in lines), "no scrollbar to sit beside"
        for line in lines:
            if "Clipboard" not in line:
                continue
            after = line[line.index("Clipboard") + len("Clipboard"):]
            assert after.startswith(" "), f"badge is flush: {line!r}"

    def test_the_badge_is_still_right_aligned(self):
        lines = self._render()
        badged = [l for l in lines if "Clipboard" in l]
        assert badged
        # One blank column, then the scrollbar column: the badge ends two
        # short of the pane, not further in.
        for line in badged:
            assert line.rstrip().endswith("Clipboard") or \
                line.index("Clipboard") + len("Clipboard") >= len(line) - 2

    def test_the_insets_are_pixels_on_a_vector_backend_and_a_column_on_a_grid(
            self):
        """A whole column would be a gulf where pixels are available, and a
        grid cannot express less than one."""
        from keyhac.ui.candidate_row import (
            CandidateRow, _LEADING_PX, _TRAILING_PX)

        class _Ctx:
            def __init__(self, vector, base_w):
                self.vector_shapes = vector
                self.base_size = (base_w, 1)

        row = CandidateRow("x", "y")
        for px in (_LEADING_PX, _TRAILING_PX):
            assert row._inset(_Ctx(False, 8), px) == 1.0
            assert row._inset(_Ctx(True, 8), px) == px / 8
            assert row._inset(_Ctx(True, 0), px) == 0.0

    @pytest.mark.parametrize("line_break", [
        "\n", "\r", "\r\n", "\v", "\f", "\x85", " ", " "])
    def test_a_row_holds_one_line_whatever_the_text_carries(self, line_break):
        """A control's name or a tab's title may hold a line break, and on
        Windows a row's text reaching DirectWrite with one raised out of
        WM_PAINT with a puikit older than the fix: no list, and one traceback
        per paint."""
        from keyhac.ui.candidate_row import CandidateRow

        row = CandidateRow(f"Save{line_break}File", f"Con{line_break}trol\n")
        assert row.label == "Save File"
        assert row.badge == "Con trol"

    def test_the_icon_is_not_flush_against_the_window(self):
        """The list runs to the page's edge now, with no frame of its own in
        between, so a row starting at column zero starts against the window."""
        lines = self._render()
        assert lines and all(line.startswith(" ") for line in lines if line.strip())


class TestActionsSource:
    """Everything in `extensions/`, startable without a key - the half of the
    authoring loop a key binding never covered."""

    ACTION = """
        from keyhac.core.action import ThreadedAction

        class {name}(ThreadedAction):
            \"\"\"{doc}\"\"\"
            {init}
            def run(self):
                {body}
            def finished(self, result):
                pass
    """

    def _write(self, keymap, path, name, doc, init="", body="pass"):
        import os
        import textwrap
        full = os.path.join(keymap.extensions_dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        init_dir = os.path.dirname(full)
        if init_dir != keymap.extensions_dir:
            open(os.path.join(init_dir, "__init__.py"), "a").close()
        with open(full, "w") as handle:
            handle.write(textwrap.dedent(
                self.ACTION.format(name=name, doc=doc, init=init, body=body)))

    def _source(self, engine, write):
        import os
        from keyhac.core.sources import ActionsSource
        fixture = engine(lambda keymap: keymap.define_keytable(
            focus_path_pattern="*"))
        os.makedirs(fixture.keymap.extensions_dir, exist_ok=True)
        write(fixture.keymap)
        return ActionsSource(), fixture.keymap

    def test_an_action_reads_as_its_docstring(self, engine):
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "translate.py", "Translate", "Translate the clipboard."))
        rows = source.candidates()
        assert [c.display for c in rows] == ["Translate the clipboard."]

    def test_the_badge_is_how_it_is_addressed(self, engine):
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "translate.py", "Translate", "Translate the clipboard."))
        assert source.badge(source.candidates()[0]) == "translate.Translate"

    def test_an_action_in_a_subdirectory_is_listed(self, engine):
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "mine/extract.py", "Extract", "Pull the table out."))
        assert source.badge(source.candidates()[0]) == "mine.extract.Extract"

    def test_both_the_address_and_the_summary_are_searchable(self, engine):
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "translate.py", "Translate", "Translate the clipboard."))
        text = source.candidates()[0].match_text
        assert "translate.Translate" in text and "clipboard" in text

    def test_a_class_that_is_only_callable_is_not_offered(self, engine):
        """It binds to a key perfectly well. The main thread services the hook
        and every window, so a list whose rows might block it is a list that
        can freeze the keyboard."""
        import os

        def write(keymap):
            with open(os.path.join(keymap.extensions_dir, "fast.py"), "w") as h:
                h.write('class Fast:\n    """Callable, not threaded."""\n'
                        "    def __call__(self):\n        pass\n")

        source, _keymap = self._source(engine, write)
        assert source.candidates() == []

    def test_one_needing_arguments_is_listed_and_says_so(self, engine):
        """Hiding it would read as Keyhac not seeing the file, which is a much
        worse thing to debug than a row that explains itself."""
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "deploy.py", "Deploy", "Deploy somewhere.",
            init="def __init__(self, environment):\n"
                 "                self.environment = environment"))
        row = source.candidates()[0]
        assert source.badge(row) == "needs environment"

    def test_choosing_one_that_needs_arguments_explains_rather_than_raises(
            self, engine, caplog):
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "deploy.py", "Deploy", "Deploy somewhere.",
            init="def __init__(self, environment):\n"
                 "                self.environment = environment"))
        with caplog.at_level("ERROR"):
            source.on_chosen(source.candidates()[0], 0)
        assert "environment" in caplog.text

    def test_listing_does_not_import(self, engine):
        """The property the directory has always had: a module no config.py
        imports is inert on disk."""
        import sys
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "boom.py", "Boom", "Would raise on import.",
            body="pass"))
        before = set(sys.modules)
        source.candidates()
        assert "boom" not in set(sys.modules) - before

    def test_choosing_runs_it(self, engine, tmp_path):
        marker = tmp_path / "ran"
        source, _keymap = self._source(engine, lambda km: self._write(
            km, "touch.py", "Touch", "Leaves a marker.",
            body=f"open({str(marker)!r}, 'w').close()"))
        from keyhac.core.keymap import Keymap
        Keymap._prepare_extensions(_keymap.extensions_dir)
        source.on_chosen(source.candidates()[0], 0)
        # run() is on the shared worker, so the marker appears after this
        # returns rather than during it.
        deadline = time.time() + 5
        while not marker.exists() and time.time() < deadline:
            time.sleep(0.02)
        assert marker.exists()

    def test_no_extensions_directory_is_an_empty_list(self, engine):
        from keyhac.core.sources import ActionsSource
        engine(lambda keymap: keymap.define_keytable(focus_path_pattern="*"))
        assert ActionsSource().candidates() == []


class TestStreaming:
    """A source with real work to do yields, and the window drains it a slice
    at a time between renders - so its first rows are on screen while it is
    still finding the rest."""

    class _Slow(CandidateSource):
        name = "Slow"

        def __init__(self, count=6):
            self.count = count
            self.produced = 0
            self.finished = False
            self.chosen = []

        def candidates(self):
            for index in range(self.count):
                self.produced += 1
                yield Candidate(display=f"row {index}")
            self.finished = True

        def on_chosen(self, candidate, modifier_flags):
            self.chosen.append(candidate.display)

    def _open(self, sources, ui_backend=None):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(sources)
        action()
        chooser = ChooserAction._open[1]
        if ui_backend is not None:
            self._pump(ui_backend)
        return action, chooser

    @staticmethod
    def _pump(backend, frames=40):
        """Drive the animation ticks the real event loop would.

        The pump is registered, not run, by opening the window - so a test
        that wants the streamed rows has to turn the handle, which is also
        what proves they arrive through the pump rather than from the
        constructor's argument list.
        """
        for _ in range(frames):
            backend.run_animation_ticks()

    def test_a_list_source_does_not_stream_at_all(self, ui_backend):
        """Nothing is gained by deferring rows already in hand, and much is
        lost in making every caller wait for them."""
        _action, chooser = self._open(_Fruit())
        assert chooser._pending is None
        assert len(chooser._items) == 2

    def test_a_yielding_source_arrives_through_the_pump(self, ui_backend):
        source = self._Slow()
        _action, chooser = self._open(source)
        assert chooser._items == [], "nothing should arrive before a tick"
        self._pump(ui_backend)
        assert [c.display for c in chooser._items] == [
            f"row {i}" for i in range(6)]

    def test_the_window_opens_before_the_rows_are_all_known(self, ui_backend):
        """The point of the exercise: a slice at a time, not one long wait."""
        from keyhac.ui.chooser import ChooserWindow
        seen = []

        def produce():
            for index in range(4):
                seen.append(index)
                yield Candidate(display=f"row {index}")

        chooser = ChooserWindow(ui_backend, [], pending=produce())
        assert seen == [], "the window is up before the source has been read"
        self._pump(ui_backend)
        assert seen == [0, 1, 2, 3]
        assert len(chooser._items) == 4
        chooser.dismiss()

    def test_appending_keeps_the_selection_and_the_scroll(self, ui_backend):
        """Appending never reorders: rows already passing the filter keep
        their indices, so a list still filling does not move under the hand
        choosing from it. A changed query resets both, deliberately."""
        from keyhac.ui.chooser import ChooserWindow

        rows = [Candidate(display=f"row {i}") for i in range(60)]
        chooser = ChooserWindow(ui_backend, rows)
        chooser._list.selected = 30
        chooser.panel.render()
        offset = chooser._list.offset
        assert offset > 0, "the list has to be scrolled for this to mean anything"
        chooser._append([Candidate(display="row 60")])
        assert chooser._list.selected == 30
        assert chooser._list.offset == offset
        assert [c.display for c in chooser._filtered][-1] == "row 60"
        chooser.dismiss()

    def test_an_arriving_row_that_does_not_match_is_not_shown(self, ui_backend):
        from keyhac.ui.chooser import ChooserWindow

        chooser = ChooserWindow(ui_backend, [Candidate(display="alpha")])
        chooser._edit.text = "al"
        chooser._on_filter_change("al")
        chooser._append([Candidate(display="zulu"), Candidate(display="also")])
        shown = [c.display for c in chooser._filtered]
        # Ranked, not appended in arrival order: both start with the query, so
        # the shorter one wins.
        assert shown == ["also", "alpha"]
        assert len(chooser._items) == 3, "it is still a candidate, just filtered"
        chooser.dismiss()

    def test_switching_scope_abandons_what_the_last_one_was_producing(
            self, ui_backend):
        """By dropping the iterator - nothing has to be told to stop."""
        from keyhac.core.source import ChooserPage
        from puikit.event import Event, EventType
        source = self._Slow(count=200)
        _action, chooser = self._open([ChooserPage("Slow", [source]),
                                       ChooserPage("Fruit", [_Fruit()])])
        # Deliberately without pumping: opening registers the drain, it does
        # not run it, so the switch lands while the source is untouched.
        assert source.produced == 0
        chooser._on_event(Event(type=EventType.KEY, key="right"))
        assert chooser._pending is None
        assert [c.display for c in chooser._items] == ["apple", "apricot"]
        # And it stays abandoned: the ticks that follow belong to the page
        # now showing, and the old generator is simply never asked again.
        self._pump(ui_backend)
        assert source.produced == 0 and source.finished is False

    def test_choosing_a_streamed_row_still_reaches_its_source(self, ui_backend):
        source = self._Slow()
        _action, chooser = self._open(source, ui_backend)
        chooser._finish(chooser._filtered[2], 0)
        assert source.chosen == ["row 2"]

    def test_a_source_that_yields_nothing_is_not_an_error(self, ui_backend):
        class _Empty(CandidateSource):
            def candidates(self):
                return iter(())

        _action, chooser = self._open(_Empty(), ui_backend)
        assert chooser._items == []


class TestRanking:
    """A window merging several sources cannot show them concatenated: a
    thousand clipboard entries would bury every menu command behind them."""

    def _chooser(self, ui_backend, displays):
        from keyhac.ui.chooser import ChooserWindow
        return ChooserWindow(
            ui_backend, [Candidate(display=d) for d in displays])

    def _shown(self, chooser, query):
        chooser._edit.text = query
        chooser._on_filter_change(query)
        return [c.display for c in chooser._filtered]

    def test_a_prefix_beats_a_word_start_beats_the_middle(self, ui_backend):
        chooser = self._chooser(ui_backend, [
            "autosaved backup",          # inside a word
            "File › Save As…",           # starts a word
            "Save As…",                  # starts the text
        ])
        assert self._shown(chooser, "save") == [
            "Save As…", "File › Save As…", "autosaved backup"]
        chooser.dismiss()

    def test_an_earlier_match_beats_a_later_one(self, ui_backend):
        chooser = self._chooser(ui_backend, [
            "a very long clipboard entry that mentions save at the end",
            "File › Save As…",
        ])
        assert self._shown(chooser, "save")[0] == "File › Save As…"
        chooser.dismiss()

    def test_a_shorter_row_wins_an_otherwise_equal_match(self, ui_backend):
        chooser = self._chooser(ui_backend, ["saved搜索 nonsense", "save"])
        assert self._shown(chooser, "save")[0] == "save"
        chooser.dismiss()

    def test_an_empty_query_keeps_the_order_the_sources_produced(
            self, ui_backend):
        """Clipboard history newest first, and so on. There is no match to
        judge the quality of."""
        order = ["third", "second", "first"]
        chooser = self._chooser(ui_backend, order)
        assert self._shown(chooser, "") == order
        chooser.dismiss()

    def test_rows_the_query_cannot_tell_apart_keep_their_order(self,
                                                               ui_backend):
        chooser = self._chooser(ui_backend, ["save one", "save two",
                                             "save three"])
        assert self._shown(chooser, "save") == ["save one", "save two",
                                                "save three"]
        chooser.dismiss()

    def test_a_streamed_row_is_ranked_into_place_not_appended(self,
                                                              ui_backend):
        """The point of ranking while streaming: a late arrival that is the
        best match must not sit at the bottom."""
        chooser = self._chooser(ui_backend, ["autosaved backup"])
        self._shown(chooser, "save")
        chooser._append([Candidate(display="Save As…")])
        assert [c.display for c in chooser._filtered][0] == "Save As…"
        chooser.dismiss()

    def test_the_row_under_the_selection_does_not_move(self, ui_backend):
        """Ranking wants to reorder and a list being chosen from must not
        shift, so what is kept is the candidate, not its index."""
        chooser = self._chooser(ui_backend, ["autosaved one", "autosaved two"])
        self._shown(chooser, "save")
        chooser._list.selected = 1
        standing_on = chooser._filtered[1]
        chooser._append([Candidate(display="Save As…")])   # ranks to the top
        assert chooser._filtered[0].display == "Save As…"
        assert chooser._filtered[chooser._list.selected] is standing_on
        chooser.dismiss()

    def test_nothing_is_selected_while_the_field_has_the_focus(self,
                                                              ui_backend):
        """Why the two rules do not actually conflict: rows arrive during
        exactly the window in which no row is selected."""
        chooser = self._chooser(ui_backend, ["alpha"])
        assert chooser._list.selected == -1
        chooser._append([Candidate(display="beta")])
        assert chooser._list.selected == -1
        chooser.dismiss()

    def test_the_query_is_compiled_once_per_change_not_once_per_slice(
            self, ui_backend):
        """Migemo's whole cost is building the regex; paying it on every
        frame of a streaming source would be paying it dozens of times."""
        from keyhac.core.matcher import SubstringMatcher
        from keyhac.ui.chooser import ChooserWindow

        compiles = []

        class _Counting(SubstringMatcher):
            def compile(self, query):
                compiles.append(query)
                return super().compile(query)

        chooser = ChooserWindow(ui_backend, [Candidate(display="alpha")],
                                matcher=_Counting())
        chooser._on_filter_change("a")
        before = len(compiles)
        for _ in range(5):
            chooser._append([Candidate(display="another")])
        assert len(compiles) == before
        chooser.dismiss()


class _FakeControl:
    """An element in the shape both platforms' describe() produces."""

    def __init__(self, role, name=None, name_source=None, rect=None,
                 kids=(), key=None):
        self._described = {"role": role, "name": name,
                           "name_source": name_source, "rect": rect}
        self._kids = list(kids)
        self._key = key
        self.described = 0
        self.pressed = []

    def describe(self):
        self.described += 1
        return dict(self._described)

    def role(self):
        return self._described["role"]

    def children(self):
        return self._kids

    def identity_key(self):
        return self._key

    def perform_action(self, action):
        self.pressed.append(action)
        return action == "AXPress"


class TestWindowControlsSource:
    """Discussion #112's original target, and the reason the window had to
    stop taking the keyboard focus."""

    def _rows(self, root):
        from keyhac.core.sources import _walk_controls
        return list(_walk_controls(root))

    def test_a_named_control_is_offered(self):
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", "Save", name_source="label")])
        assert [c.display for c in self._rows(root)] == ["Save"]

    def test_a_control_that_is_not_on_screen_is_not_offered(self):
        """Issue #122: VS Code reports every chat message's hover toolbar -
        scrolled out of view or not - as a 20x1 strip, and 251 of 306 rows
        were such; their outline was a one-pixel line nobody could find. A
        control outside the window is skipped too; one with no rectangle is
        kept, since it may still be pressable."""
        root = _FakeControl("AXWindow", rect=(0, 0, 800, 600), kids=[
            _FakeControl("AXButton", "Copy", rect=(500, 250, 20, 1)),
            _FakeControl("AXButton", "Below", rect=(10, 900, 40, 20)),
            _FakeControl("AXButton", "Unplaced", rect=None),
            _FakeControl("AXButton", "Save", rect=(10, 10, 40, 20)),
        ])
        assert [c.display for c in self._rows(root)] == ["Unplaced", "Save"]

    def test_windows_offscreen_flag_is_honoured(self):
        hidden = _FakeControl("Button", "Scrolled away", rect=(10, 10, 40, 20))
        hidden.is_offscreen = lambda: True
        root = _FakeControl("Window", rect=(0, 0, 800, 600), kids=[
            hidden, _FakeControl("Button", "Here", rect=(10, 40, 40, 20))])
        assert [c.display for c in self._rows(root)] == ["Here"]

    def test_same_named_controls_are_numbered(self):
        """Rows that read alike are told apart by their place in the list,
        and the outline confirms which one is which."""
        root = _FakeControl("AXWindow", rect=(0, 0, 800, 600), kids=[
            _FakeControl("AXButton", "More Actions...", rect=(10, 10, 20, 20)),
            _FakeControl("AXButton", "Save", rect=(40, 10, 20, 20)),
            _FakeControl("AXButton", "More Actions...", rect=(10, 40, 20, 20)),
            _FakeControl("AXButton", "More Actions...", rect=(10, 70, 20, 20)),
        ])
        rows = self._rows(root)
        assert [c.display for c in rows] == [
            "More Actions...", "Save", "More Actions... #2",
            "More Actions... #3"]
        assert rows[2].match_text.startswith("More Actions... "), \
            "filtering still matches the name as it is"

    def test_content_is_not_a_control(self):
        """The measured tree of a heavy application is overwhelmingly groups
        and static text - the page, not the buttons on it."""
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXStaticText", "Some prose"),
            _FakeControl("AXGroup", "A group", kids=[
                _FakeControl("AXButton", "Inside")]),
        ])
        assert [c.display for c in self._rows(root)] == ["Inside"]

    def test_a_row_is_offered_where_it_can_be_pressed(self):
        """XeFM's files are rows with a press. A native table's rows have
        none, and listing them would bury the controls under content."""
        def pressable(role, name):
            control = _FakeControl(role, name)
            control.get_action_names = lambda: ["AXPress"]
            return control

        native = _FakeControl("AXRow", "Mail from Ann")
        native.get_action_names = lambda: ["AXShowMenu"]
        root = _FakeControl("AXWindow", kids=[
            native, _FakeControl("AXRow", "says nothing"),
            _FakeControl("AXList", "/tmp", kids=[pressable("AXRow", "notes.txt")]),
            pressable("AXMenuItem", "Copy")])
        assert [c.display for c in self._rows(root)] == ["notes.txt", "Copy"]

    def test_an_unnamed_control_is_not_offered(self):
        """There is no text to filter on, so the row would be one nobody can
        reach."""
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", None),
            _FakeControl("AXButton", "")])
        assert self._rows(root) == []

    def test_where_the_name_came_from_travels_with_the_row(self):
        """It decides what else can find the element: one reachable only
        through its tooltip cannot be found by find(name=...) either."""
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", "Bold", name_source="description")])
        assert self._rows(root)[0].provenance == "description"

    def test_the_screen_rectangle_travels_too(self):
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", "Save", rect=(10, 20, 30, 40))])
        assert self._rows(root)[0].rect == (10, 20, 30, 40)

    def test_the_role_is_the_badge(self):
        from keyhac.core.sources import WindowControlsSource
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXCheckBox", "Wrap")])
        row = self._rows(root)[0]
        assert WindowControlsSource().badge(row) == "AXCheckBox"

    def test_a_menu_item_is_a_control_like_any_other(self):
        """How a Windows menu reaches the user at all. There is no menu page
        there - the bar is not an OS-level part and fills only when it opens -
        so the window's own top-level items are listed here, and choosing one
        opens that menu, which is what clicking it does."""
        root = _FakeControl("Window", kids=[
            _FakeControl("MenuBar", "Application", kids=[
                _FakeControl("MenuItem", "File"),
                _FakeControl("MenuItem", "Edit")])])
        assert [c.display for c in self._rows(root)] == ["File", "Edit"]

    def test_an_element_reached_twice_is_reported_once(self):
        """A table's cells are children of their row *and* of their column, so
        without the dedupe every cell of every table appears twice."""
        cell = _FakeControl("AXButton", "Cell", key="cell-1")
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXGroup", "row", kids=[cell]),
            _FakeControl("AXGroup", "column", kids=[cell]),
        ])
        assert [c.display for c in self._rows(root)] == ["Cell"]

    def test_the_tree_comes_from_element_and_not_from_native(self):
        """The Control page's half of the same bug: on Windows `native` is
        the HWND wrapper, which has no children to walk, so the page came up
        empty. See TestMenuItemsSource's twin."""
        import keyhac.core.sources as src

        tree = _FakeControl("Window", kids=[_FakeControl("Button", "Save")])

        class _Win:  # the Windows shape: native is the window itself
            element = tree

            @property
            def native(self):
                return self

        class _Keymap:
            get_active_window = staticmethod(_Win)

        original = src.Keymap.get_instance
        src.Keymap.get_instance = staticmethod(lambda: _Keymap())
        try:
            rows = list(src.WindowControlsSource().candidates())
        finally:
            src.Keymap.get_instance = original
        assert [c.display for c in rows] == ["Save"]

    def test_a_platform_without_identities_is_not_deduped_away(self):
        """UI Automation's control view is a real tree and returns no key;
        two distinct buttons must not collapse into one."""
        root = _FakeControl("Window", kids=[
            _FakeControl("Button", "One"), _FakeControl("Button", "Two")])
        assert [c.display for c in self._rows(root)] == ["One", "Two"]

    def test_it_yields_before_it_has_finished_walking(self):
        """The whole reason it can be used at all: a heavy application takes
        hundreds of milliseconds, and the first controls should not wait."""
        from keyhac.core.sources import _walk_controls
        deep = _FakeControl("AXButton", "Last")
        for _ in range(20):
            deep = _FakeControl("AXGroup", "g", kids=[deep])
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", "First"), deep])
        walk = _walk_controls(root)
        assert next(walk).display == "First"

    def test_the_walk_is_bounded(self):
        from keyhac.core import sources
        root = _FakeControl("AXWindow", kids=[
            _FakeControl("AXButton", f"Button {i}") for i in range(50)])
        original = sources._CONTROLS_MAX_NODES
        sources._CONTROLS_MAX_NODES = 10
        try:
            assert len(self._rows(root)) < 50
        finally:
            sources._CONTROLS_MAX_NODES = original

    def test_choosing_presses_it(self):
        from keyhac.core.sources import WindowControlsSource
        button = _FakeControl("AXButton", "Save")
        row = self._rows(_FakeControl("AXWindow", kids=[button]))[0]
        WindowControlsSource().on_chosen(row, 0)
        assert button.pressed == ["AXPress"]

    def test_no_front_window_is_an_empty_list(self, ui_backend):
        import keyhac.core.sources as src

        class _Keymap:
            get_active_window = staticmethod(lambda: None)

        original = src.Keymap.get_instance
        src.Keymap.get_instance = staticmethod(lambda: _Keymap())
        try:
            assert list(src.WindowControlsSource().candidates()) == []
        finally:
            src.Keymap.get_instance = original

    def test_only_the_elements_worth_reporting_are_described(self):
        """describe() is a batched read of nine attributes, and most of a
        window's tree is content this will never report. Reading the role
        first and describing only what matters took VS Code's 4000-node walk
        from 588 ms to 346."""
        passed_through = _FakeControl("AXGroup", "a group")
        button = _FakeControl("AXButton", "Save", name_source="label")
        root = _FakeControl("AXWindow", kids=[passed_through, button])
        self._rows(root)
        assert passed_through.described == 0
        assert button.described == 1


class TestScopeCaching:
    """Tabbing between pages used to re-read each one. What makes keeping
    them safe is not a guess about staleness: the dismissal watch closes the
    window the moment the front window changes, so nothing a page read can
    have gone stale while the window is still up."""

    class _Counting(CandidateSource):
        def __init__(self, name, rows):
            self.name = name
            self.rows = rows
            self.reads = 0

        def candidates(self):
            self.reads += 1
            return [Candidate(display=r) for r in self.rows]

    def _open(self, pages):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(pages)
        action()
        return action, ChooserAction._open[1]

    def _scoped(self, *sources):
        from keyhac.core.source import ChooserPage
        return [ChooserPage(s.name, [s]) for s in sources]

    def _tab(self, chooser, shift=False):
        """Move one page. Named for the key it used to be; the gesture is an
        arrow now, and these tests are about paging rather than about which
        key does it."""
        from puikit.event import Event, EventType
        chooser._on_event(Event(type=EventType.KEY,
                                key="left" if shift else "right"))

    def test_a_scope_is_read_once_per_window(self, ui_backend):
        slow = self._Counting("Slow", ["a", "b"])
        other = self._Counting("Other", ["c"])
        _action, chooser = self._open(self._scoped(slow, other))
        assert slow.reads == 1
        self._tab(chooser)                      # right, to Other
        self._tab(chooser, shift=True)          # left, back to Slow
        assert slow.reads == 1, "coming back re-read it"
        assert [c.display for c in chooser._items] == ["a", "b"]

    def test_reopening_the_window_does_read_again(self, ui_backend):
        """The cache is the window's, not the process's - a new window is a
        new question about a screen that has had time to move."""
        source = self._Counting("Slow", ["a"])
        action, _chooser = self._open(
            self._scoped(source, self._Counting("Other", ["c"])))
        action()                                # closes
        action()                                # opens again
        assert source.reads == 2

    def test_a_half_read_scope_resumes_rather_than_restarting(self,
                                                              ui_backend):
        from keyhac.core.source import ChooserPage
        from keyhac.actions import ChooserAction, ShowCandidates

        produced = []

        class _Streaming(CandidateSource):
            name = "Streaming"

            def candidates(self):
                for index in range(6):
                    produced.append(index)
                    yield Candidate(display=f"row {index}")

        action = ShowCandidates([ChooserPage("Streaming", [_Streaming()]),
                                 ChooserPage("Other", [_Fruit()])])
        action()
        chooser = ChooserAction._open[1]
        ui_backend.run_animation_ticks()
        seen = len(produced)
        assert seen > 0
        self._tab(chooser)
        self._tab(chooser, shift=True)          # back
        for _ in range(40):
            ui_backend.run_animation_ticks()
        assert produced == list(range(6)), "the generator restarted"

    def test_a_source_shared_between_scopes_is_read_once(self, ui_backend):
        """The everything-page and a page of its own should not walk the
        same menu bar twice for one press of one key."""
        from keyhac.core.source import ChooserPage
        shared = self._Counting("Shared", ["a", "b"])
        _action, chooser = self._open([
            ChooserPage("All", [shared, self._Counting("Other", ["c"])]),
            ChooserPage("Just it", [shared]),
        ])
        assert shared.reads == 1
        self._tab(chooser)
        assert shared.reads == 1
        assert [c.display for c in chooser._items] == ["a", "b"]

    def test_two_separately_built_sources_are_two_sources(self, ui_backend):
        """Which is the right answer when they differ - two SnippetsSource
        with different snippets are not interchangeable."""
        from keyhac.core.source import ChooserPage
        one = self._Counting("One", ["a"])
        two = self._Counting("Two", ["b"])
        _action, chooser = self._open([ChooserPage("First", [one]),
                                       ChooserPage("Second", [two])])
        self._tab(chooser)
        assert (one.reads, two.reads) == (1, 1)
        assert [c.display for c in chooser._items] == ["b"]

    def test_a_shared_streaming_source_carries_its_progress_across(self,
                                                                   ui_backend):
        """A row read in one page starts the other from where this one got
        to, rather than from nothing."""
        from keyhac.core.source import ChooserPage
        from keyhac.actions import ChooserAction, ShowCandidates

        produced = []

        class _Streaming(CandidateSource):
            name = "Streaming"

            def candidates(self):
                for index in range(6):
                    produced.append(index)
                    yield Candidate(display=f"row {index}")

        shared = _Streaming()
        ShowCandidates([ChooserPage("All", [shared]), ChooserPage("Just it", [shared])])()
        chooser = ChooserAction._open[1]
        for _ in range(40):
            ui_backend.run_animation_ticks()
        assert produced == list(range(6))
        self._tab(chooser)
        for _ in range(40):
            ui_backend.run_animation_ticks()
        assert produced == list(range(6)), "the shared source was read again"
        assert len(chooser._items) == 6

class TestFillingIsNotAnnounced:
    """The window used to carry a "… N" note while a source was still being
    read.  It was answering a real question - a query that has not matched
    *yet* reads as one that never will - but the question was only real
    because filling took seconds.  It takes a fifth of one now, so the note
    described a state the user never saw, in a slot beside the query where
    something appearing and vanishing is its own distraction."""

    def _open(self, produce):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(produce)
        action()
        return ChooserAction._open[1]

    def test_nothing_is_drawn_beside_the_query_while_reading(self, ui_backend):
        def produce():
            for index in range(10):
                time.sleep(0.001)
                yield Candidate(display=f"row {index}")

        chooser = self._open(produce)
        ui_backend.run_animation_ticks()
        assert chooser._pending is not None, "it finished in one slice"
        assert not hasattr(chooser, "_progress")

    def test_the_rows_still_arrive(self, ui_backend):
        """Removing the note is a change to what is *said* about the filling,
        not to the filling."""
        def produce():
            for index in range(10):
                yield Candidate(display=f"row {index}")

        chooser = self._open(produce)
        for _ in range(20):
            ui_backend.run_animation_ticks()
        assert len(chooser._items) == 10
        assert chooser._pending is None


class TestCallableShape:
    """A bare callable keeps the shape it produced. Materialising a generator
    here would throw its streaming away silently, and turning a list into one
    would make every list source stream for nothing."""

    def test_a_callable_that_yields_streams(self, ui_backend):
        from keyhac.actions import ChooserAction, ShowCandidates

        def produce():
            yield Candidate(display="a")
            yield Candidate(display="b")

        ShowCandidates(produce)()
        chooser = ChooserAction._open[1]
        assert chooser._pending is not None
        assert chooser._items == []
        ui_backend.run_animation_ticks()
        assert [c.display for c in chooser._items] == ["a", "b"]

    def test_a_callable_that_returns_a_list_does_not(self, ui_backend):
        from keyhac.actions import ChooserAction, ShowCandidates
        ShowCandidates(lambda: [Candidate(display="a")])()
        chooser = ChooserAction._open[1]
        assert chooser._pending is None
        assert [c.display for c in chooser._items] == ["a"]




from keyhac.ui.chooser import _POINTER_OUTSET  # noqa: E402


class TestPointingAtTheSelection:
    """Discussion #112's argument for `node.highlight()`: a row that cannot
    describe itself - an icon-only control listed by its tooltip - is a row
    whose text does not settle *which* one it is. Lighting the real one up is
    the only confirmation available."""

    class _Marks:
        """Stands in for the backend's screen marks."""

        def __init__(self):
            self.made = []

        def mark_screen(self, x, y, w=None, h=None, **kwargs):
            mark = _FakeMark(x, y, w, h)
            self.made.append(mark)
            return mark

    def _chooser(self, ui_backend, rows):
        from keyhac.ui.chooser import ChooserWindow
        marks = self._Marks()
        chooser = ChooserWindow(ui_backend, rows)
        chooser._backend = marks
        return chooser, marks

    def _rows(self):
        return [Candidate(display="Save", rect=(10, 20, 30, 40)),
                Candidate(display="Open", rect=(50, 60, 70, 80))]

    def test_stepping_into_the_list_points_at_the_first_row(self, ui_backend):
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        # Set out from the control so a small one stays visible (#122).
        o = _POINTER_OUTSET
        assert [(m.x, m.y, m.w, m.h) for m in marks.made] == [
            (10 - o, 20 - o, 30 + 2 * o, 40 + 2 * o)]
        assert not marks.made[0].closed
        chooser.dismiss()

    def test_moving_the_selection_moves_the_mark(self, ui_backend):
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        chooser._navigate("down")
        assert len(marks.made) == 2
        assert marks.made[0].closed, "the previous outline should be gone"
        assert (marks.made[1].x, marks.made[1].y) == (50 - _POINTER_OUTSET,
                                                      60 - _POINTER_OUTSET)
        chooser.dismiss()

    def test_jumping_to_the_last_row_moves_the_mark_with_it(self, ui_backend):
        """Every move of the selection goes through the window's own
        _navigate, so the outline follows. Letting the ListView answer
        Home/End itself moved the highlight and left the mark on the row the
        selection had just left."""
        from puikit.event import Event, EventType
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        chooser._on_event(Event(type=EventType.KEY, key="end"))
        assert chooser._list.selected == 1
        assert (marks.made[-1].x, marks.made[-1].y) == (50 - _POINTER_OUTSET,
                                                       60 - _POINTER_OUTSET)
        chooser.dismiss()

    def test_leaving_the_list_stops_pointing(self, ui_backend):
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        chooser._focus_edit()
        assert marks.made[0].closed
        assert chooser._pointer is None
        chooser.dismiss()

    def test_a_row_with_no_place_on_screen_points_at_nothing(self, ui_backend):
        """A clipboard entry is not anywhere."""
        chooser, marks = self._chooser(
            ui_backend, [Candidate(display="some copied text")])
        chooser._navigate("down")
        assert marks.made == []
        chooser.dismiss()

    def test_an_unchanged_selection_redraws_nothing(self, ui_backend):
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        chooser._point_at_selection()
        chooser._point_at_selection()
        assert len(marks.made) == 1

    def test_closing_the_window_takes_the_mark_with_it(self, ui_backend):
        chooser, marks = self._chooser(ui_backend, self._rows())
        chooser._navigate("down")
        chooser._finish(chooser._filtered[0], 0)
        assert marks.made[0].closed

    def test_a_platform_that_cannot_mark_is_not_an_error(self, ui_backend):
        class _Refuses:
            def mark_screen(self, *a, **k):
                raise RuntimeError("no marks here")

        from keyhac.ui.chooser import ChooserWindow
        chooser = ChooserWindow(ui_backend, self._rows())
        chooser._backend = _Refuses()
        chooser._navigate("down")
        assert chooser._pointer is None
        chooser.dismiss()


class _FakeMark:
    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.closed = False

    def close(self):
        self.closed = True


class TestPressingAChosenElement:
    """`_press`: the one "press this" both element sources use."""

    class _Element:
        def __init__(self, offers, presses=(), focusable=False):
            self._offers = offers
            self._presses = presses
            self._focusable = focusable
            self.tried = []
            self.focused = False

        def get_action_names(self):
            if self._offers is None:
                raise AttributeError("this platform does not say")
            return list(self._offers)

        def perform_action(self, name):
            self.tried.append(name)
            return name in self._presses

        def set_focus(self):
            self.focused = self._focusable
            return self._focusable

    def test_only_the_actions_the_element_offers_are_tried(self):
        """A name from the other platform is not a miss to try past - it is
        one this platform has never heard of, and Windows logs a warning for
        each. Probing blind put "Unknown UI Automation action: 'AXPress'" in
        the console on every press there."""
        from keyhac.core.sources import _press
        element = self._Element(["Invoke", "Expand"], presses=["Invoke"])
        assert _press(element)
        assert element.tried == ["Invoke"], "AXPress is not a Windows action"

    def test_an_element_that_cannot_say_is_probed_in_order(self):
        from keyhac.core.sources import _press
        element = self._Element(None, presses=["Invoke"])
        assert _press(element)
        assert element.tried == ["AXPress", "Invoke"]

    def test_an_element_nothing_presses_says_so(self):
        from keyhac.core.sources import _press
        assert not _press(self._Element(["Invoke"]))

    @pytest.mark.parametrize("offers,expected", [
        (["Select", "Expand", "Collapse"], "Select"),   # a tab, a tree row
        (["Toggle"], "Toggle"),                          # a toggle button
        (["Expand", "Collapse"], "Expand"),              # a menu item, a header
        (["Invoke", "Select"], "Invoke"),                # run it before selecting
    ])
    def test_what_a_click_would_do_decides_the_order(self, offers, expected):
        """macOS says all of this with one word (AXPress); UIA gives each its
        own pattern. A list of only Invoke refused every tab in VS Code's
        activity bar - "Extensions (Ctrl+Shift+X)" was one of them."""
        from keyhac.core.sources import _press
        element = self._Element(offers, presses=offers)
        assert _press(element)
        assert element.tried == [expected]

    def test_a_row_with_no_press_pattern_is_focused_instead(self):
        """A text field has none - and clicking one is how the caret gets into
        it, so focusing it *is* pressing it. Chromium's list items have none
        either (26 of them in VS Code)."""
        from keyhac.core.sources import _press
        element = self._Element([], focusable=True)
        assert _press(element)
        assert element.focused

    def test_a_row_that_cannot_even_be_focused_says_no(self):
        from keyhac.core.sources import _press
        element = self._Element([], focusable=False)
        assert not _press(element)


def _mouse_events(hook):
    return [event for event, _replay in hook.sent_mouse]


class _ScreenControl:
    """A control that also answers the platform's "what is at this point?".

    `element_at_point` lives on the class on both platforms, so the fake puts
    it there too - `_is_at` looks it up on `type(element)`.
    """

    #: What the screen reports at any point, for the test that set it.
    at_point = None

    def __init__(self, role="AXButton", name="Save", rect=(100, 200, 40, 20),
                 key=None, parent=None, scrolls_to=None):
        self._described = {"role": role, "name": name, "name_source": "label",
                           "rect": rect}
        self._key = key
        self._parent = parent
        #: Where scrolling it into view puts it, and None for a control the
        #: application cannot bring into view.
        self.scrolls_to = scrolls_to
        self.scrolled = 0
        self.pressed = []

    @staticmethod
    def element_at_point(x, y):
        return _ScreenControl.at_point

    def describe(self):
        return dict(self._described)

    def role(self):
        return self._described["role"]

    def children(self):
        return []

    def identity_key(self):
        return self._key

    def parent(self):
        return self._parent

    def get_action_names(self):
        names = ["AXPress"]
        if self.scrolls_to is not None:
            names.append("AXScrollToVisible")
        return names

    def perform_action(self, action):
        if action == "AXScrollToVisible":
            self.scrolled += 1
            self._described["rect"] = self.scrolls_to
            _ScreenControl.at_point = self      # now the point is on it
            return True
        self.pressed.append(action)
        return True


class TestClickingAChosenControl:
    """A chosen control is clicked where it is, not pressed.

    An accessibility press is *accepted* by applications that then do nothing
    with it: measured in VS Code, AXPress on the panel's Problems tab returns
    success and switches nothing unless the application has been told an
    assistive client is present (AXEnhancedUserInterface), which is a global
    mode the chooser has no business turning on. There is no error to report
    and nothing happens, so the click - which no widget can accept and
    ignore - goes first, guarded by a hit test.
    """

    @pytest.fixture(autouse=True)
    def _no_stale_screen(self):
        yield
        _ScreenControl.at_point = None

    def _keymap(self, engine):
        return engine(lambda keymap: keymap.define_keytable(
            focus_path_pattern="*"))

    def _choose(self, control):
        from keyhac.core.candidate import Candidate
        from keyhac.core.sources import WindowControlsSource
        described = control.describe()
        WindowControlsSource().on_chosen(
            Candidate(display=described["name"], payload=control,
                      rect=described["rect"]), 0)

    def test_the_control_is_clicked_where_it_is(self, engine):
        """The centre of the control, reached as a place, not a distance: a
        hand on the mouse meanwhile cannot add to it. The button goes with the
        place again, once the screen has been asked again with the pointer
        there."""
        e = self._keymap(engine)
        control = _ScreenControl(rect=(100, 200, 40, 20), key="target")
        _ScreenControl.at_point = control
        self._choose(control)
        assert _mouse_events(e.hook) == [
            ("to", 120, 210),           # (100,100) -> the centre
            ("to", 120, 210),           # the place tested, with the button
            ("left", True), ("left", False),
            ("to", 100, 100),           # and back where the user left it
        ]
        assert control.pressed == [], "the press is the fallback, not the act"

    def test_the_pointer_ends_where_it_started(self, engine):
        """Parked on the control it would raise a tooltip and change what the
        user's next click means."""
        e = self._keymap(engine)
        origin = e.hook.cursor_pos()
        control = _ScreenControl(key="target")
        _ScreenControl.at_point = control
        self._choose(control)
        assert e.hook.cursor_pos() == origin

    def test_the_label_inside_the_control_still_counts(self, engine):
        """What the screen reports at the middle of a control is usually its
        label - two levels down in VS Code - so the walk goes up from there."""
        e = self._keymap(engine)
        control = _ScreenControl(key="target")
        group = _ScreenControl(role="AXGroup", key="group", parent=control)
        _ScreenControl.at_point = _ScreenControl(
            role="AXStaticText", key="text", parent=group)
        self._choose(control)
        assert ("left", True) in [event for event, _ in e.hook.sent_mouse]

    def test_something_over_the_control_is_pressed_instead(self, engine):
        """A click would land on whatever is in front, which is worse than
        not clicking - so an unproven point falls through to the press."""
        e = self._keymap(engine)
        control = _ScreenControl(key="target")
        _ScreenControl.at_point = _ScreenControl(
            role="AXWindow", name="Something else", key="other")
        self._choose(control)
        assert _mouse_events(e.hook) == []
        assert control.pressed == ["AXPress"]

    def test_a_control_out_of_view_is_scrolled_to_and_then_clicked(self, engine):
        """The one refusal the application itself can fix. A row picked by
        name is one the user wants acted on, and scrolling to reveal it is
        what a person would do before clicking it."""
        e = self._keymap(engine)
        control = _ScreenControl(rect=(100, 200, 40, 20), key="target",
                                 scrolls_to=(300, 400, 40, 20))
        _ScreenControl.at_point = _ScreenControl(key="other", name="Something")
        self._choose(control)
        assert control.scrolled == 1
        assert _mouse_events(e.hook) == [
            ("to", 320, 410),           # the centre it moved to
            ("to", 320, 410),
            ("left", True), ("left", False),
            ("to", 100, 100),
        ]
        assert control.pressed == []

    def test_the_scroll_happens_on_the_way_to_a_click_only(self, engine):
        """Never while the selection is merely moving through the list: a
        list that scrolls the document you are reading it against changes
        what it is describing."""
        from keyhac.core.sources import _walk_controls
        e = self._keymap(engine)
        control = _ScreenControl(key="target", scrolls_to=(300, 400, 40, 20))
        list(_walk_controls(_FakeControl("AXWindow", kids=[])))
        assert control.scrolled == 0

    def _immediate_loop(self, monkeypatch):
        """A loop that runs call_later straight away, so the look-again is
        exercised without the test waiting on a clock."""
        from keyhac.ui import runtime

        class _Loop:
            def call_later(self, delay, callback):
                callback()

        monkeypatch.setattr(runtime, "backend", _Loop())

    def _looks_that_clear_after(self, monkeypatch, control, covering, after):
        looks = []

        def at_point(x, y):
            looks.append((x, y))
            return control if len(looks) > after else covering

        monkeypatch.setattr(_ScreenControl, "element_at_point",
                            staticmethod(at_point))
        return looks

    def test_a_control_under_the_chooser_is_looked_at_again(self, engine,
                                                            monkeypatch):
        """The window this row was chosen from closes on its own clock: asked
        to close inside the key handler, off the screen a beat later. Until it
        is, it is over the control the user just pointed at - it is the one
        window guaranteed to be."""
        self._immediate_loop(monkeypatch)
        e = self._keymap(engine)
        popped = []
        e.keymap.pop_balloon = lambda *args, **kwargs: popped.append(args)
        control = _ScreenControl(key="target", name="Problems")
        covering = _ScreenControl(key="chooser", name="Keyhac")
        looks = self._looks_that_clear_after(monkeypatch, control, covering, 1)

        self._choose(control)
        # The first look, then the two of the click: before and after the move.
        assert len(looks) == 3, "it gave up on the first look"
        assert control.pressed == [], "it clicked, once the window had gone"
        assert popped == [], "and said nothing, because nothing went wrong"

    def test_a_control_covered_for_good_is_reported_in_the_end(self, engine,
                                                               monkeypatch):
        """The looks are bounded: another application's window is not going to
        move, and the user is owed the message rather than a longer wait."""
        from keyhac.core.sources import _COVERED_LOOKS

        self._immediate_loop(monkeypatch)
        e = self._keymap(engine)
        popped = []
        e.keymap.pop_balloon = lambda *args, **kwargs: popped.append(args)
        control = _ScreenControl(key="target", name="Problems")
        covering = _ScreenControl(key="other", name="Something")
        looks = self._looks_that_clear_after(monkeypatch, control, covering, 99)

        self._choose(control)
        assert len(looks) == _COVERED_LOOKS + 1
        assert control.pressed == ["AXPress"]
        assert popped, "the user was told nothing"

    def test_a_control_that_cannot_be_reached_says_so_on_screen(self, engine):
        """A logger.error alone is what "nothing happened and nothing was
        reported" looked like: the console is not up during a keyboard flow."""
        e = self._keymap(engine)
        popped = []
        e.keymap.pop_balloon = lambda *args, **kwargs: popped.append(args)
        control = _ScreenControl(key="target", name="Problems")
        _ScreenControl.at_point = _ScreenControl(key="other", name="Something")
        self._choose(control)
        assert popped, "the user was told nothing"
        name, text, timeout = popped[0][:3]
        assert name == "Chooser"
        assert "Problems" in text and "could not click" in text
        assert control.pressed == ["AXPress"], "the press is still tried"

    def test_a_platform_with_no_hit_test_says_nothing(self, engine):
        """Windows does not verify its ElementFromPoint yet, and a warning in
        front of every press there would be noise, not news."""
        e = self._keymap(engine)
        popped = []
        e.keymap.pop_balloon = lambda *args, **kwargs: popped.append(args)
        control = _FakeControl("AXButton", "Save", rect=(100, 200, 40, 20))
        from keyhac.core.candidate import Candidate
        from keyhac.core.sources import WindowControlsSource
        WindowControlsSource().on_chosen(
            Candidate(display="Save", payload=control), 0)
        assert popped == []
        assert control.pressed == ["AXPress"]

    def test_a_control_with_no_rectangle_is_pressed(self, engine):
        e = self._keymap(engine)
        control = _ScreenControl(rect=None, key="target")
        _ScreenControl.at_point = control
        self._choose(control)
        assert _mouse_events(e.hook) == []
        assert control.pressed == ["AXPress"]

    def test_a_platform_that_cannot_say_presses(self, engine):
        """`_FakeControl` has no element_at_point, which is every platform
        layer written before the hit test existed."""
        e = self._keymap(engine)
        control = _FakeControl("AXButton", "Save", rect=(100, 200, 40, 20))
        from keyhac.core.candidate import Candidate
        from keyhac.core.sources import WindowControlsSource
        WindowControlsSource().on_chosen(
            Candidate(display="Save", payload=control), 0)
        assert _mouse_events(e.hook) == []
        assert control.pressed == ["AXPress"]

    def test_without_an_identity_the_description_stands_in(self, engine):
        """Windows answers None to identity_key - its control view is a real
        tree - and None == None would make every element the same one."""
        e = self._keymap(engine)
        control = _ScreenControl(key=None)
        _ScreenControl.at_point = _ScreenControl(key=None)   # same description
        self._choose(control)
        assert ("left", True) in _mouse_events(e.hook)

    def test_a_different_description_is_a_different_element(self, engine):
        e = self._keymap(engine)
        control = _ScreenControl(key=None)
        _ScreenControl.at_point = _ScreenControl(key=None, rect=(9, 9, 9, 9))
        self._choose(control)
        assert _mouse_events(e.hook) == []
        assert control.pressed == ["AXPress"]


class TestBackgroundSources:
    """A source that touches nothing of Keyhac's says so, and its walk moves
    off the main thread - which is the whole difference between a window that
    fills in a fifth of a second and one that takes ten."""

    class _Background(CandidateSource):
        name = "Background"
        background = True

        def __init__(self, count=5):
            self.count = count
            self.thread = None

        def candidates(self):
            import threading
            self.called_on = threading.current_thread().name
            return self._walk()

        def _walk(self):
            import threading
            for index in range(self.count):
                self.thread = threading.current_thread().name
                yield Candidate(display=f"bg {index}")

    class _Foreground(CandidateSource):
        name = "Foreground"

        def candidates(self):
            for index in range(3):
                yield Candidate(display=f"fg {index}")

    def _open(self, sources):
        from keyhac.actions import ChooserAction, ShowCandidates
        action = ShowCandidates(sources)
        action()
        return action, ChooserAction._open[1]

    def test_the_rows_arrive(self, ui_backend):
        """The still backend has no thread to hand them back to, so the walk
        is drained inline - but it is still drained."""
        source = self._Background()
        _, chooser = self._open([source])
        assert [c.display for c in chooser._items] == [
            "bg 0", "bg 1", "bg 2", "bg 3", "bg 4"]

    def test_candidates_is_called_before_the_generator_moves(self, ui_backend):
        """`candidates()` runs on the calling thread whatever `background`
        says: a source resolves what it needs from the UI there, and only the
        walk it returns is free to move."""
        source = self._Background()
        self._open([source])
        assert source.called_on == "MainThread"

    def test_the_two_kinds_are_drained_separately(self, ui_backend):
        """Merging them into one generator would put every row of both on
        whichever thread drained first."""
        rows, pending, _, background = self._collect(
            [self._Foreground(), self._Background()])
        assert [c.display for c in pending] == ["fg 0", "fg 1", "fg 2"]
        assert [c.display for c in background] == [
            "bg 0", "bg 1", "bg 2", "bg 3", "bg 4"]

    def test_a_window_with_only_foreground_sources_asks_for_no_worker(
            self, ui_backend):
        rows, pending, _, background = self._collect([self._Foreground()])
        assert background is None and pending is not None

    def test_a_window_with_only_background_sources_needs_no_slices(
            self, ui_backend):
        rows, pending, _, background = self._collect([self._Background()])
        assert pending is None and background is not None

    @staticmethod
    def _collect(sources):
        from keyhac.actions import ShowCandidates
        action = ShowCandidates(sources)
        action._read = {}
        action._owners = {}
        action._page = 0
        return action._collect()

    def test_a_list_source_is_never_a_worker_s_business(self, ui_backend):
        """`background` says where a *generator* is drained. A source with its
        rows already in hand has nothing to drain."""
        class Listy(CandidateSource):
            background = True

            def candidates(self):
                return [Candidate(display="here already")]

        rows, pending, _, background = self._collect([Listy()])
        assert [c.display for c in rows] == ["here already"]
        assert pending is None and background is None

    def test_closing_the_window_stops_the_walk(self, ui_backend):
        """A walk outliving its window would deliver rows into a window that
        is gone, and go on reading the screen to do it."""
        source = self._Background(count=3)
        _, chooser = self._open([source])
        chooser._bg_stop = __import__("threading").Event()
        chooser.dismiss()
        assert chooser._bg_stop is None, "dismiss left the walk running"

    def test_switching_scope_stops_the_walk_first(self, ui_backend):
        """The generator the worker is draining is about to be handed to
        another page; two consumers of one generator is not a race that can
        be tidied up afterwards."""
        import threading
        from keyhac.actions import ChooserAction, ShowCandidates
        from keyhac.core.source import ChooserPage
        action = ShowCandidates([ChooserPage("A", [self._Background()]),
                                 ChooserPage("B", [self._Background()])])
        action()
        chooser = ChooserAction._open[1]
        chooser._bg_stop = threading.Event()
        stopped = chooser._bg_stop
        chooser.switch_page(1)
        assert stopped.is_set(), "the page switch left the old walk running"

    def test_a_callable_source_can_declare_it(self, ui_backend):
        """The case the flag is really for outside Keyhac's own sources: a
        callable reading a file, a subprocess, the network."""
        from keyhac.core.source import CallableSource

        def produce():
            yield Candidate(display="from a worker")

        source = CallableSource(produce, "Files", background=True)
        assert source.background is True
        _, chooser = self._open([source])
        assert [c.display for c in chooser._items] == ["from a worker"]

    def test_callable_source_still_binds_positionally(self):
        """The parameter is appended last with the old default, so every
        CallableSource already written keeps working."""
        from keyhac.core.source import CallableSource
        source = CallableSource(lambda: [], "Name", None)
        assert source.background is False

    def test_the_built_in_accessibility_sources_declare_it(self):
        """These are what the flag was added for: a few thousand round trips
        into another application, and nothing of Keyhac's touched."""
        from keyhac.core.sources import MenuItemsSource, WindowControlsSource
        assert MenuItemsSource.background is True
        assert WindowControlsSource.background is True

    def test_an_ordinary_source_does_not(self):
        """The default has to be the main thread: a source that touches the
        UI or the keymap is only correct there."""
        from keyhac.core.sources import ClipboardHistorySource
        assert CandidateSource.background is False
        assert ClipboardHistorySource.background is False


class _FakeApps:
    def __init__(self, apps):
        self.apps = apps
        self.launched = []

    def installed_apps(self):
        return self.apps

    def launch(self, app_name):
        self.launched.append(app_name)


class TestApplicationsSource:

    def _source(self, engine, apps):
        from keyhac.core.sources import ApplicationsSource
        fixture = engine(lambda keymap: None)
        fixture.keymap.app_control = _FakeApps(apps)
        return ApplicationsSource(), fixture.keymap.app_control

    def test_rows_are_sorted_by_name_whatever_the_case(self, engine):
        source, _ = self._source(engine, [("zed", "/A/zed.app"), ("Mail", "/A/Mail.app"),
                                          ("calc", "/A/calc.app")])
        assert [c.display for c in source.candidates()] == ["calc", "Mail", "zed"]

    def test_the_english_file_name_finds_a_localized_row(self, engine):
        source, _ = self._source(engine, [("ターミナル", "/A/Terminal.app")])
        [row] = source.candidates()
        assert row.display == "ターミナル" and "Terminal" in row.match_text
        # The folder is not matched: "app" would then find every row.
        assert "/A" not in row.match_text

    def test_it_reads_on_a_worker(self):
        from keyhac.core.sources import ApplicationsSource
        assert ApplicationsSource.background is True

    def test_nothing_to_list_with_no_app_control(self, engine):
        from keyhac.core.sources import ApplicationsSource
        fixture = engine(lambda keymap: None)
        fixture.keymap.app_control = None
        assert list(ApplicationsSource().candidates()) == []

    def test_choosing_launches_through_a_threaded_action(self, engine, monkeypatch):
        from keyhac.core import sources

        started = []
        monkeypatch.setattr(sources.LaunchApplication, "__call__",
                            lambda action: started.append(action.app_name))
        source, _ = self._source(engine, [("Mail", "/A/Mail.app")])
        [row] = source.candidates()
        source.on_chosen(row, 0)
        assert started == ["/A/Mail.app"]

    def test_the_base_platform_lists_nothing(self):
        from keyhac.platform.base import AppControl
        assert AppControl.installed_apps(None) == []

    def test_macos_finds_bundles_without_looking_inside_them(self, tmp_path):
        pytest.importorskip("AppKit")
        from keyhac.platform.mac.apps import find_app_bundles
        (tmp_path / "Mail.app" / "Contents" / "Helper.app").mkdir(parents=True)
        (tmp_path / "Utilities" / "Terminal.app").mkdir(parents=True)
        (tmp_path / "a" / "b" / "c" / "Deep.app").mkdir(parents=True)
        (tmp_path / ".hidden" / "Hidden.app").mkdir(parents=True)
        (tmp_path / "notes.txt").write_text("")
        found = {os.path.basename(p) for p in find_app_bundles(str(tmp_path))}
        assert found == {"Mail.app", "Terminal.app"}
        assert find_app_bundles(str(tmp_path / "missing")) == []


class _FakeTabElement:
    def __init__(self, role, name=None, identifier=None, kids=()):
        self._role, self._name, self._identifier = role, name, identifier
        self._kids = list(kids)
        self.pressed = []

    def role(self):
        return self._role

    def describe(self):
        return {"role": self._role, "name": self._name, "identifier": self._identifier}

    def children(self):
        return self._kids

    def get_action_names(self):
        return ["AXPress"]

    def perform_action(self, name):
        self.pressed.append(name)
        return True


class _FakeBrowserWindow:
    def __init__(self, app_name, element):
        self.app_name, self.element = app_name, element
        self.title = "t"
        self.activated = 0

    def activate(self):
        self.activated += 1
        return True


def _E(role, name=None, *kids, identifier=None):
    return _FakeTabElement(role, name, identifier, kids)


class TestBrowserTabsSource:

    def _rows(self, *windows):
        from keyhac.core.sources import _walk_browser_windows
        return list(_walk_browser_windows(windows))

    def _names(self, root, app="Google Chrome"):
        return [c.display for c in self._rows(_FakeBrowserWindow(app, root))]

    def test_macos_chromium_tabs_are_radio_buttons_in_a_tab_group(self):
        root = _E("AXWindow", "w", _E("AXGroup", None, _E("AXTabGroup", None,
                  _E("AXRadioButton", "One"), _E("AXRadioButton", "Two"))))
        assert self._names(root) == ["One", "Two"]

    def test_safari_tabs_are_found_by_identifier_not_by_its_tab_group(self):
        """Safari's AXTabGroup holds the page, and its tab bar is not one."""
        root = _E("AXWindow", "w", _E("AXOpaqueProviderGroup", "Tab bar",
                  _E("AXRadioButton", "One", identifier="TabBarTab?isActive=true")))
        assert self._names(root, "Safari") == ["One"]

    def test_a_radio_button_elsewhere_is_not_a_tab(self):
        root = _E("AXWindow", "w", _E("AXGroup", None, _E("AXRadioButton", "Small")))
        assert self._names(root) == []

    def test_windows_tabs_are_tab_items(self):
        root = _E("Window", "w", _E("Tab", "Tab bar", _E("TabItem", "One")))
        assert self._names(root, "msedge") == ["One"]

    @pytest.mark.parametrize("page", ["AXWebArea", "Document"])
    def test_a_page_is_not_entered(self, page):
        """A carousel's thumbnails are radio buttons in a tab group."""
        root = _E("AXWindow", "w", _E(page, None, _E("AXTabGroup", None,
                  _E("AXRadioButton", "Thumbnail"), _E("TabItem", "Section"))))
        assert self._names(root) == []

    @pytest.mark.parametrize("name,title", [
        ("Issues - Memory usage - 234 MB", "Issues"),
        ("Netflix - Audio playing - Memory usage - 367 MB", "Netflix"),
        ("Wikipedia - Memory usage - 47.2 MB", "Wikipedia"),
        ("Audio playing tips", "Audio playing tips"),
        ("A - B", "A - B"),
    ])
    def test_chromiums_status_is_taken_off_the_title(self, name, title):
        root = _E("Window", "w", _E("TabItem", name))
        assert self._names(root, "chrome") == [title]

    def test_only_browser_windows_are_read(self, engine, monkeypatch):
        from keyhac.core.sources import BrowserTabsSource

        tab = _E("Window", "w", _E("TabItem", "Mine"))
        other = _E("Window", "w", _E("TabItem", "Not a browser"))
        fixture = engine(lambda keymap: None)
        fixture.keymap.window_provider = object()
        monkeypatch.setattr(fixture.keymap, "list_windows", lambda: [
            _FakeBrowserWindow("Code", other), _FakeBrowserWindow("msedge", tab)])
        assert [c.display for c in BrowserTabsSource().candidates()] == ["Mine"]

    def test_choosing_presses_the_tab_then_brings_the_window_forward(
            self, engine, monkeypatch):
        from keyhac.core.sources import BrowserTabsSource

        tab = _E("AXRadioButton", "One")
        window = _FakeBrowserWindow(
            "Safari", _E("AXWindow", "w", _E("AXTabGroup", None, tab)))
        [row] = self._rows(window)
        queued = []
        fixture = engine(lambda keymap: None)
        monkeypatch.setattr(fixture.keymap, "call_on_main_thread", queued.append)
        BrowserTabsSource().on_chosen(row, 0)
        assert tab.pressed == [] and window.activated == 0
        queued[0]()
        assert tab.pressed == ["AXPress"] and window.activated == 1

    def test_a_refused_press_leaves_the_window_where_it_is(self, engine, monkeypatch):
        from keyhac.core import sources

        tab = _E("AXRadioButton", "One")
        window = _FakeBrowserWindow(
            "Safari", _E("AXWindow", "w", _E("AXTabGroup", None, tab)))
        [row] = self._rows(window)
        monkeypatch.setattr(sources, "_press", lambda element: False)
        fixture = engine(lambda keymap: None)
        monkeypatch.setattr(fixture.keymap, "call_on_main_thread", lambda act: act())
        sources.BrowserTabsSource().on_chosen(row, 0)
        assert window.activated == 0


class _FakeBookmarkApps:
    def __init__(self, dirs=(), running=None):
        # running: bundle identifier -> (pid, application element)
        self.dirs, self.running = list(dirs), running or {}
        self.opened, self.activated = [], []

    def browser_data_dirs(self):
        return self.dirs

    def running_app_element(self, bundle_id):
        return self.running.get(bundle_id)

    def open_url_in_browser(self, browser, url, profile):
        self.opened.append((browser, url, profile))

    def activate_pid(self, pid):
        self.activated.append(pid)
        return True


def _chromium_profile(data_dir, folder, *entries, file="Bookmarks"):
    profile = data_dir / folder
    profile.mkdir(parents=True, exist_ok=True)
    (profile / file).write_text(json.dumps({"roots": {
        "bookmark_bar": {"name": "Bookmarks bar", "type": "folder", "children": list(entries)},
        "sync_transaction_version": "1",
    }}), encoding="utf-8")


def _url(name, url):
    return {"type": "url", "name": name, "url": url}


def _folder(name, *children):
    return {"type": "folder", "name": name, "children": list(children)}


class _FakeSafariApp:
    def __init__(self, bar):
        self.bar = bar

    def menu_bar(self):
        return self.bar


def _browser_app(*items, title="Bookmarks", identifier=None):
    menu = _E("AXMenuBarItem", title, _E("AXMenu", None, *items), identifier=identifier)
    return _FakeSafariApp(_E("AXMenuBar", None, _E("AXMenuBarItem", "File"), menu))


def _safari(*items):
    return _FakeBookmarkApps(running={
        "com.apple.Safari": (42, _browser_app(*items, identifier="SafariBookmarksMenu"))})


class TestBrowserBookmarksSource:

    def _rows(self, control):
        from keyhac.core.sources import BrowserBookmarksSource
        return list(BrowserBookmarksSource._rows(control))

    def test_folders_are_followed_and_kept_in_the_row(self, tmp_path):
        _chromium_profile(tmp_path, "Default", _url("News", "https://news.example/"),
                          _folder("Work", _folder("Docs", _url("Spec", "https://spec.example/"))))
        rows = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        assert [c.display for c in rows] == ["News", "Spec"]
        spec = rows[1]
        assert spec.extras["folder"] == "Work › Docs"
        # By title, URL or folder.
        assert all(word in spec.match_text for word in ("Spec", "spec.example", "Docs"))

    def test_a_bookmarklet_is_not_offered(self, tmp_path):
        _chromium_profile(tmp_path, "Default", _url("Run", "javascript:alert(1)"),
                          _url("Inline", "data:text/html,x"), _url("Flag", "--renderer-cmd-prefix=x"),
                          _url("Settings", "chrome://settings"), _url("Web", "https://a.example/"))
        rows = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        assert [c.display for c in rows] == ["Settings", "Web"]

    def test_a_bookmark_with_no_title_shows_its_url(self, tmp_path):
        _chromium_profile(tmp_path, "Default", _url("", "https://a.example/"))
        rows = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        assert rows[0].display == "https://a.example/"

    def test_account_bookmarks_are_read_too(self, tmp_path):
        _chromium_profile(tmp_path, "Default", _url("Local", "https://l.example/"))
        _chromium_profile(tmp_path, "Default", _url("Account", "https://a.example/"),
                          file="AccountBookmarks")
        rows = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        assert [c.display for c in rows] == ["Local", "Account"]

    def test_one_profile_shows_only_the_browser(self, tmp_path):
        from keyhac.core.sources import BrowserBookmarksSource
        _chromium_profile(tmp_path, "Default", _url("A", "https://a.example/"))
        [row] = self._rows(_FakeBookmarkApps([("Edge", str(tmp_path))]))
        assert BrowserBookmarksSource().badge(row) == "Edge"

    def test_profiles_are_told_apart_by_the_name_the_browser_shows(self, tmp_path):
        from keyhac.core.sources import BrowserBookmarksSource
        _chromium_profile(tmp_path, "Default", _url("A", "https://a.example/"))
        _chromium_profile(tmp_path, "Profile 2", _url("B", "https://b.example/"))
        (tmp_path / "Local State").write_text(json.dumps(
            {"profile": {"info_cache": {"Profile 2": {"name": "Work"}}}}), encoding="utf-8")
        (tmp_path / "Guest Profile").mkdir()
        (tmp_path / "Guest Profile" / "Bookmarks").write_text("{}", encoding="utf-8")
        rows = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        source = BrowserBookmarksSource()
        assert [source.badge(c) for c in rows] == ["Chrome · Default", "Chrome · Work"]
        assert rows[1].extras["profile"] == "Profile 2"

    @pytest.mark.parametrize("content", ["not json", "[]", '{"roots": 3}',
                                         '{"roots": {"a": {"children": [7, {"type": "url"}]}}}'])
    def test_a_damaged_file_gives_no_rows_and_no_error(self, tmp_path, content):
        (tmp_path / "Default").mkdir()
        (tmp_path / "Default" / "Bookmarks").write_text(content, encoding="utf-8")
        assert self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))])) == []

    def test_a_browser_that_is_not_installed_gives_no_rows(self, tmp_path):
        assert self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path / "missing"))])) == []

    def test_choosing_opens_it_in_its_browser_and_profile(self, tmp_path, engine, monkeypatch):
        from keyhac.core import sources
        monkeypatch.setattr(sources.ThreadedAction, "__call__", lambda action: action.run())
        _chromium_profile(tmp_path, "Profile 2", _url("A", "https://a.example/"))
        control = _FakeBookmarkApps([("Edge", str(tmp_path))])
        fixture = engine(lambda keymap: None)
        fixture.keymap.app_control = control
        [row] = self._rows(control)
        sources.BrowserBookmarksSource().on_chosen(row, 0)
        assert control.opened == [("Edge", "https://a.example/", "Profile 2")]

    def test_the_preview_says_the_url_and_folder(self, tmp_path):
        from keyhac.core.sources import BrowserBookmarksSource
        _chromium_profile(tmp_path, "Default", _folder("Work", _url("A", "https://a.example/")))
        [row] = self._rows(_FakeBookmarkApps([("Chrome", str(tmp_path))]))
        fields = dict(BrowserBookmarksSource().preview(row).fields)
        assert fields["URL"] == "https://a.example/" and fields["Folder"] == "Work"

    def test_safari_bookmarks_are_told_from_its_commands_by_identifier(self):
        control = _safari(
            _E("AXMenuItem", "Add Bookmark…", identifier="AddBookmark"),
            _E("AXMenuItem", "Favorites", _E("AXMenu", None,
               _E("AXMenuItem", "Apple", identifier="goToFromMenuItem:"),
               _E("AXMenuItem", "Open in New Tabs", identifier="openAllInNewTabsFromMenuItem:"))),
            _E("AXMenuItem", "Top", identifier="goToFromMenuItem:"))
        rows = self._rows(control)
        assert [c.display for c in rows] == ["Apple", "Top"]
        assert rows[0].extras["folder"] == "Favorites"
        assert "Favorites" in rows[0].match_text

    def test_a_browser_is_only_read_while_it_runs(self):
        assert self._rows(_FakeBookmarkApps()) == []

    def test_chrome_bookmarks_are_told_from_its_commands_by_identifier(self):
        app = _browser_app(
            _E("AXMenuItem", "Bookmark Manager", identifier="commandDispatch:"),
            _E("AXMenuItem", "Team", _E("AXMenu", None,
               _E("AXMenuItem", "Spec", identifier="openBookmarkMenuItem:"),
               _E("AXMenuItem", "Inner", _E("AXMenu", None,
                  _E("AXMenuItem", "Deep", identifier="openBookmarkMenuItem:"))))))
        rows = self._rows(_FakeBookmarkApps(running={"com.google.Chrome": (7, app)}))
        assert [c.display for c in rows] == ["Spec", "Deep"]
        assert rows[1].extras["folder"] == "Team › Inner"
        assert rows[0].extras["badge"] == "Chrome" and rows[0].extras["pid"] == 7

    def test_edge_is_read_as_chrome_is(self):
        app = _browser_app(_E("AXMenuItem", "Spec", identifier="openBookmarkMenuItem:"))
        rows = self._rows(_FakeBookmarkApps(running={"com.microsoft.edgemac": (8, app)}))
        assert [c.extras["badge"] for c in rows] == ["Edge"]

    def test_a_menu_in_another_language_is_found_by_its_bookmarks(self):
        app = _browser_app(_E("AXMenuItem", "Spec", identifier="openBookmarkMenuItem:"),
                           title="Lesezeichen")
        rows = self._rows(_FakeBookmarkApps(running={"com.google.Chrome": (7, app)}))
        assert [c.display for c in rows] == ["Spec"]

    def test_the_menu_named_bookmarks_is_read_first_and_alone(self):
        history = _E("AXMenuBarItem", "History", _E("AXMenu", None,
                     _E("AXMenuItem", "Elsewhere", identifier="openBookmarkMenuItem:")))
        bookmarks = _E("AXMenuBarItem", "Bookmarks", _E("AXMenu", None,
                       _E("AXMenuItem", "Spec", identifier="openBookmarkMenuItem:")))
        app = _FakeSafariApp(_E("AXMenuBar", None, history, bookmarks))
        rows = self._rows(_FakeBookmarkApps(running={"com.google.Chrome": (7, app)}))
        assert [c.display for c in rows] == ["Spec"]

    def _choose(self, engine, monkeypatch, press=lambda element: True, new_tab=True):
        """Choose Safari's one bookmark, and answer what was pressed, in order."""
        from keyhac.core import sources
        items = [_E("AXMenuItem", "Top", identifier="goToFromMenuItem:")]
        if new_tab:
            items.append(_E("AXMenuItem", "New Tab", identifier="newTab"))
        control = _safari(*items)
        fixture = engine(lambda keymap: None)
        fixture.keymap.app_control = control
        monkeypatch.setattr(fixture.keymap, "call_on_main_thread", lambda act: act())
        monkeypatch.setattr(sources, "_menu_shortcut",
                            lambda e: "Cmd-T" if e.describe()["name"] == "New Tab" else "")
        pressed = []

        def record(element):
            pressed.append(element.describe()["name"])
            return press(element)

        monkeypatch.setattr(sources, "_press", record)
        [row] = self._rows(control)
        sources.BrowserBookmarksSource().on_chosen(row, 0)
        return pressed, control

    def test_choosing_from_a_menu_opens_a_new_tab_then_the_bookmark(self, engine, monkeypatch):
        pressed, control = self._choose(engine, monkeypatch)
        assert pressed == ["New Tab", "Top"]
        assert control.activated == [42]

    def test_with_no_new_tab_command_the_page_still_opens(self, engine, monkeypatch):
        pressed, control = self._choose(engine, monkeypatch, new_tab=False)
        assert pressed == ["Top"]
        assert control.activated == [42]

    def test_a_refused_press_does_not_bring_the_browser_forward(self, engine, monkeypatch):
        pressed, control = self._choose(engine, monkeypatch, press=lambda element: False)
        assert pressed == ["New Tab", "Top"]
        assert control.activated == []

    def test_nothing_to_list_with_no_app_control(self, engine):
        from keyhac.core.sources import BrowserBookmarksSource
        fixture = engine(lambda keymap: None)
        fixture.keymap.app_control = None
        assert list(BrowserBookmarksSource().candidates()) == []

    def test_the_base_platform_has_no_browsers(self):
        from keyhac.platform.base import AppControl
        assert AppControl.browser_data_dirs(None) == []
        assert AppControl.running_app_element(None, "x") is None

    @pytest.mark.parametrize("default, browsers", [
        ("chrome.exe", ["Chrome"]),
        ("MSEDGE.EXE", ["Edge"]),
        ("firefox.exe", []),
        (None, ["Chrome", "Edge"]),
    ])
    def test_windows_reads_only_the_default_browser(self, monkeypatch, default, browsers):
        from keyhac.platform.win import apps
        monkeypatch.setenv("LOCALAPPDATA", "local")
        monkeypatch.setattr(apps, "_default_browser_executable", lambda: default)
        assert [name for name, _ in apps.WinAppControl().browser_data_dirs()] == browsers

    @pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
    def test_windows_answers_with_a_file_name(self):
        from keyhac.platform.win import apps
        default = apps._default_browser_executable()
        assert default is None or default.casefold().endswith(".exe")


class TestTwoWalksOfOneSource:
    """Leaving a page stops its worker only between rows, so the old walk can
    still be inside a background source's generator when the new page starts
    walking it.  Entering one generator from two threads raised "generator
    already executing" and lost the rest of the page."""

    def test_the_second_walk_waits_and_misses_nothing(self):
        import threading
        from keyhac.core.source import ChooserPage
        from keyhac.actions import ShowCandidates

        inside, release = threading.Event(), threading.Event()

        class _Slow(CandidateSource):
            name = "Slow"
            background = True

            def candidates(self):
                yield Candidate(display="row 0")
                inside.set()
                release.wait(5)
                for index in range(1, 4):
                    yield Candidate(display=f"row {index}")

        shared = _Slow()
        action = ShowCandidates([ChooserPage("All", [shared]),
                                 ChooserPage("Just it", [shared])])
        action._owners, action._read, action._page = {}, {}, 0
        first = action._collect()[3]
        got_first, got_second, errors = [], [], []

        def walk(generator, into, stop_after=None):
            try:
                for candidate in generator:
                    into.append(candidate.display)
                    if stop_after is not None and len(into) >= stop_after:
                        return
            except Exception as error:      # pragma: no cover - the bug
                errors.append(error)

        old = threading.Thread(target=walk, args=(first, got_first, 2))
        old.start()
        assert inside.wait(5)               # the old walk is inside next()
        action._page = 1
        second = action._collect()[3]
        new = threading.Thread(target=walk, args=(second, got_second))
        new.start()
        release.set()
        old.join(5)
        new.join(5)
        assert errors == []
        assert got_first == ["row 0", "row 1"]
        # The new page started from the snapshot ["row 0"], so what the old
        # walk read after it still reaches this page.
        assert got_second == ["row 1", "row 2", "row 3"]
