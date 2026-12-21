"""UIElement - macOS Accessibility automation for configs (port of
keyhac-mac's KeyhacCore_UIElement, in PyObjC). Exposed as Focus.native."""

import functools
import glob
import os

import ApplicationServices as AS
import Quartz
from AppKit import NSRunningApplication, NSWorkspace
from Foundation import NSArray, NSDictionary

from desktop_io.uitree import (
    Unresponsive, _first_name, _refuse_if_budget_spent, _spend_budget)

#: Ceiling on one accessibility call into another application, in seconds -
#: the same 250 ms as Windows' UIA calls (#172), for the same reason.
#:
#: Set on the system-wide element, it is the default for *every* AX element
#: in the process (measured, issue #175: a fresh, never-capped application
#: element read a blocked app in 105 ms with 0.1 s set there, 1,523 ms with
#: nothing set - the OS default is ~1.5 s). An element's own setting overrides
#: it, as the menu walk's MENU_TIMEOUT does.
#:
#: Sized against two measurements. Healthy reads take 3-31 ms (#45), and an
#: application animating back from the Dock fails 0.1 s reads for 200-400 ms
#: (design-notes), which is what made 100 ms too tight once a timeout raises.
#: And the event tap is disabled after a callback stalls 1.0-1.5 s (#175), so
#: with a key event paying at most one timeout (_ax), 250 ms leaves room.
AX_MESSAGING_TIMEOUT = 0.25

#: The AX error a call cut short by the messaging timeout answers.
kAXErrorCannotComplete = -25204


def _ax(call, *args):
    """Make one AX call, raising `Unresponsive` when the timeout cut it short.

    Every AX call in the element API goes through here (issue #175). A call
    answering kAXErrorCannotComplete ends the read it interrupts - a walk or
    a text read pays the timeout once, not once per element it had left -
    and inside a key event it spends the event's budget, so every later call
    in that event raises without being made. The Windows twin is _com_call.
    """
    _refuse_if_budget_spent()
    result = call(*args)
    err = result[0] if isinstance(result, tuple) else result
    if err == kAXErrorCannotComplete:
        _spend_budget()
        raise Unresponsive(
            f"the application did not answer accessibility within "
            f"{AX_MESSAGING_TIMEOUT * 1000:.0f} ms - it is busy or hung")
    return result

_AX_TYPES = {
    "point": AS.kAXValueCGPointType, "size": AS.kAXValueCGSizeType,
    "rect": AS.kAXValueCGRectType, "range": AS.kAXValueCFRangeType,
}

#: What UIElement.describe() reads, in one batched call.  Order matters only
#: in that the results come back positionally.
_DESCRIBE_ATTRS = ["AXRole", "AXTitle", "AXValue", "AXDescription", "AXHelp",
                   "AXDOMIdentifier", "AXIdentifier", "AXPosition", "AXSize"]

#: Descent bound for UIElement.get_text()'s leaf collection.
_TEXT_MAX_DEPTH = 12

#: How far up from the focused element contains_focus() looks - the twin of
#: the Windows constant of the same name, and bounded for the same reason.
FOCUS_ANCESTOR_LIMIT = 4


def _ax_get(element, attribute):
    """One attribute, or None when the element does not have it or a call
    fails - except a timeout, which raises `Unresponsive` (see `_ax`).

    MacFocusProvider's twin, kept here because focus.py imports this module and
    not the other way round.
    """
    try:
        err, value = _ax(AS.AXUIElementCopyAttributeValue, element, attribute,
                         None)
    except Unresponsive:
        raise
    except Exception:
        return None
    return None if err != 0 else value


def _pid_of(element):
    """The process an AX element belongs to, or None.

    A local call, not a round trip: it reads the port the element already
    carries, so asking costs nothing even on the key dispatch path.
    """
    try:
        err, pid = AS.AXUIElementGetPid(element, None)
    except Exception:
        return None
    return int(pid) if err == 0 else None


@functools.lru_cache(maxsize=64)
def _ships_a_renderer(bundle_path: str) -> bool:
    """Whether an application bundle carries a Chromium renderer helper.

    Cached per bundle: this is a filesystem walk, and `describe_screen` asks it
    of whatever window is in front.  Bundles do not change while they run.
    """
    frameworks = os.path.join(bundle_path, "Contents", "Frameworks")
    return bool(
        # Electron keeps the helper directly under Frameworks ...
        glob.glob(os.path.join(frameworks, "*Helper (Renderer).app"))
        # ... a Chromium browser inside its versioned framework.
        or glob.glob(os.path.join(frameworks, "*.framework", "Versions", "*",
                                  "Helpers", "*Helper (Renderer).app")))


def app_name_of(pid) -> str | None:
    """The application name for a pid - what `define_keytable(app=...)` and
    `Window.app_name` are written against.

    `localizedName()` of the same `NSRunningApplication` class
    `NSWorkspace.frontmostApplication()` returns, so the string an existing
    configuration matches on is unchanged wherever the two sources agree on
    the process.

    None where the pid names no running application: a focused process that is
    not one (a helper, or one already gone) has no name a configuration could
    have been written against, and an unnamed focus matches no `app=` table,
    which is the safe outcome.  Borrowing the frontmost application's name for
    it would put back exactly the divergence issue #45 is about.
    """
    if pid is None:
        return None
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return str(app.localizedName()) if app else None


def focused_application(system_wide=None, timeout=None) -> tuple:
    """The application that holds the keyboard focus now, as `(element, pid)`.

    **Two steps, because the system-wide element answers only some callers.**
    `AXUIElementCreateSystemWide()` lists AXFocusedApplication and
    AXFocusedUIElement among its attributes and then answers
    kAXErrorCannotComplete for both in a process that has never created an
    `NSApplication` - instantly, not on a timeout, and with the messaging
    timeout raised to two seconds it is still instant.  Calling
    `NSApplication.sharedApplication()` flips the same read to a success and
    nothing else about the process changes (measured 2026-09-13, macOS 26.6.2,
    `tools/mac_focus_pass.py`).  So Keyhac takes the primary read and a bare
    script or a pytest run takes the fallback, which is why the fallback has
    to stay even though the application Keyhac ships never reaches it that
    way.

    It is reached inside Keyhac too, just for the other reason: the read is
    served by the front application, so a front application busy for longer
    than the messaging timeout answers kAXErrorCannotComplete after the full
    wait - which raises `Unresponsive` (issue #175), caught here: the
    fallback asks NSWorkspace, which asks no application.  In a key event
    that timeout is the event's one, so the caller's next AX read raises at
    once and `get_focus` settles for the application.

    **Why the pid comes from the element and not from `NSWorkspace`.** These
    are two different questions - "which application did the user last
    activate" and "which application is the keyboard talking to" - and
    `MacFocusProvider.get_focus` used to ask both and put the two answers in
    one `Focus`, so `focus.app_name` could name one application while
    `focus.element` belonged to another.  That is not only a reporting
    problem: `app_name` is what `define_keytable(app=...)` matches on, and the
    actions in the table it selects then act on `focus.element`.  One answer
    to both halves is the point of this function (issue #45).

    Args:
        system_wide: The system-wide element to ask first.  MacFocusProvider
            passes its own, which carries a messaging timeout so a hung
            application cannot stall key dispatch; a fresh one is made here
            when there is nothing to reuse.
        timeout: Messaging timeout to put on the *returned* element, in
            seconds, overriding the process-wide default.  Usually not
            needed: a timeout set on the system-wide element is the default
            for every AX element in the process (measured, issue #175), so
            the element handed back is already bounded by
            AX_MESSAGING_TIMEOUT.

    Returns:
        `(application element, pid)`, or `(None, None)` when neither source
        will say.  The pid can be None on its own only if the element refuses
        to name its process, which would leave a caller with an element it
        cannot attribute.
    """
    ref = (system_wide if system_wide is not None
           else AS.AXUIElementCreateSystemWide())

    try:
        app = _ax_get(ref, "AXFocusedApplication")
    except Unresponsive:
        app = None
    pid = _pid_of(app) if app is not None else None

    if app is None:
        running = NSWorkspace.sharedWorkspace().frontmostApplication()
        if running is None:
            return None, None
        pid = int(running.processIdentifier())
        app = AS.AXUIElementCreateApplication(pid)

    if timeout is not None:
        AS.AXUIElementSetMessagingTimeout(app, timeout)
    return app, pid


def own_app_in_front() -> bool:
    """Whether Keyhac itself is the front application - asked without AX.

    Keyhac's own windows do not exist to Keyhac's APIs (issue #173), and the
    reads that find "the focused thing" are served by the front application:
    with Keyhac in front they would be AX into our own process, which
    crashes off the main thread - and the APIs run on whichever thread calls
    them. So they ask this first and answer None. NSRunningApplication's
    properties are atomic, which makes the check safe from any thread.
    """
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    return front is not None and int(front.processIdentifier()) == os.getpid()


def focused_element(system_wide=None) -> "UIElement | None":
    """The element that holds the keyboard focus now, or None.

    The application is resolved by `focused_application()`, shared with
    `MacFocusProvider.get_focus`: the focus predicates below were written on a
    machine with no Mac, re-derived the system-wide read without its fallback,
    and fell back to the element's own AXFocused instead - which answers
    `has_focus()`'s question and not `contains_focus()`'s, so every container
    that really did contain the focus reported False.  One resolution for
    every caller is what stops that from being re-derived a third time.

    Args:
        system_wide: The system-wide element to ask first, passed through to
            `focused_application()`.

    Returns:
        The focused element, or None when nothing has the focus and when the
        answer cannot be got.  Not knowing is None rather than a guess - the
        choice `MacFocusProvider.get_focused_element` documents, and issue
        #44's lesson about handing back something that merely resembles it.
    """
    if own_app_in_front():
        return None
    app, pid = focused_application(system_wide)
    if app is None or pid == os.getpid():
        return None
    element = _ax_get(app, "AXFocusedUIElement")
    return UIElement(element) if element is not None else None


def _from_ax(value):
    if value is None:
        return None
    if AS.CFGetTypeID(value) == AS.AXUIElementGetTypeID():
        return UIElement(value)
    if AS.CFGetTypeID(value) == AS.AXValueGetTypeID():
        ax_type = AS.AXValueGetType(value)
        ok, out = AS.AXValueGetValue(value, ax_type, None)
        if not ok:
            return None
        if ax_type == AS.kAXValueCGPointType:
            return (out.x, out.y)
        if ax_type == AS.kAXValueCGSizeType:
            return (out.width, out.height)
        if ax_type == AS.kAXValueCGRectType:
            return (out.origin.x, out.origin.y, out.size.width, out.size.height)
        if ax_type == AS.kAXValueCFRangeType:
            # PyObjC hands a CFRange back as a plain (location, length) tuple,
            # not as a struct - unlike CGPoint/CGSize/CGRect just above, which
            # do arrive with named fields. Reading .location therefore raised
            # AttributeError on every range attribute (AXSelectedTextRange,
            # AXVisibleCharacterRange), which is most of the caret vocabulary.
            if isinstance(out, (tuple, list)):
                return (out[0], out[1])
            return (out.location, out.length)
        return None
    # AX collections arrive as NSArray/NSDictionary proxies, which are NOT
    # list/dict instances - matching only the Python types silently turned
    # e.g. AXWindows into its str() description (issue #6).
    if isinstance(value, (list, tuple, NSArray)):
        return [_from_ax(v) for v in value]
    if isinstance(value, (dict, NSDictionary)):
        return {str(k): _from_ax(value[k]) for k in value}
    if isinstance(value, (str, int, float, bool)):
        return value
    try:  # NSString/NSNumber bridge
        return str(value)
    except Exception:
        return None


def _to_ax(type_name, value):
    if type_name == "bool":
        return bool(value)
    if type_name == "number":
        return float(value)
    if type_name == "int":
        # AXLineForIndex / AXRangeForLine take an integer index; the float
        # "number" builds a CFNumber of the wrong type for them.
        return int(value)
    if type_name == "string":
        return str(value)
    if type_name == "point":
        return AS.AXValueCreate(AS.kAXValueCGPointType, Quartz.CGPoint(*value))
    if type_name == "size":
        return AS.AXValueCreate(AS.kAXValueCGSizeType, Quartz.CGSize(*value))
    if type_name == "rect":
        return AS.AXValueCreate(AS.kAXValueCGRectType,
                                Quartz.CGRect(Quartz.CGPoint(value[0], value[1]),
                                              Quartz.CGSize(value[2], value[3])))
    if type_name == "range":
        return AS.AXValueCreate(AS.kAXValueCFRangeType, AS.CFRange(*value[:2]))
    raise ValueError(f"Unknown AX value type: {type_name}")


class UIElement:
    """A UI element in the macOS Accessibility tree."""

    def __init__(self, ref):
        self._ref = ref

    def process_id(self) -> int | None:
        """The process this element belongs to - a local read, asking the
        application nothing, so it answers even when that application hangs.
        `UI.node` uses it to keep Keyhac's own windows out of the API."""
        return _pid_of(self._ref)

    def get_attribute_names(self) -> list[str]:
        err, names = _ax(AS.AXUIElementCopyAttributeNames, self._ref, None)
        return [str(n) for n in names] if err == 0 and names else []

    def get_attribute_value(self, name: str):
        err, value = _ax(AS.AXUIElementCopyAttributeValue, self._ref, name, None)
        return _from_ax(value) if err == 0 else None

    def get_attribute_values(self, names: list[str]) -> dict:
        """Read several attributes in one call.

        Every accessibility read is a round trip into the other application,
        answered on *its* main thread, so the count of them - not the amount
        of data - is what a tree walk costs. Reading seven attributes of a
        menu item one at a time costs seven round trips; this costs one.

        Args:
            names: Attribute names, in this platform's vocabulary
                ("AXRole", "AXTitle", ...).

        Returns:
            A dict from name to value. An attribute the element does not
            have maps to None, so a caller reads the result the same way
            whether the element answered or not.
        """
        err, values = _ax(AS.AXUIElementCopyMultipleAttributeValues, 
            self._ref, list(names), 0, None)
        if err != 0 or values is None:
            return {name: None for name in names}
        return dict(zip(names, [_from_ax(v) for v in values]))

    def set_attribute_value(self, name: str, type_name: str, value) -> bool:
        """Write an attribute, and report whether the OS accepted it.

        Args:
            name: Attribute name ("AXPosition", "AXValue", ...).
            type_name: How to convert value: "bool", "number", "int",
                "string", "point", "size", "rect" or "range".
            value: The new value.

        Returns:
            Whether the write was accepted.  Acceptance is not the effect:
            some applications take writes that change nothing.
        """
        return _ax(AS.AXUIElementSetAttributeValue, 
            self._ref, name, _to_ax(type_name, value)) == 0

    def set_focus(self) -> None:
        """Ask for the keyboard focus (the macOS half of the Windows
        UIElement.set_focus()).  Whether it landed is `has_focus()` /
        `contains_focus()`.

        Returns nothing on purpose: AX takes AXFocused writes that do nothing,
        so the write is not the verdict, and there are two honest verdicts
        this layer cannot choose between for the caller.  A caller that
        forgets to check gets None, which is falsy - the failure lands in the
        safe direction.
        """
        self.set_attribute_value("AXFocused", "bool", True)

    def has_focus(self) -> bool:
        """Whether the system-wide keyboard focus is on *this* element.

        Checked against the system-wide AXFocusedUIElement, not this element's
        own AXFocused: an element in a background application can hold its
        application's focus while the keyboard goes somewhere else entirely.
        Anything about to send keystrokes needs to know which of those it has,
        because the failure is not "nothing happens", it is text typed into
        whatever the user was actually looking at.  (Measured on Windows,
        where the same is true of a page element in a browser that is behind
        another window.)

        Answered through `focused_element()`, which is also why there is no
        AXFocused fallback here any more: when the focus cannot be read at
        all, False is the safe answer, and the element's own flag was the one
        this docstring exists to warn against.
        """
        focused = focused_element()
        return (focused is not None
                and bool(AS.CFEqual(focused._ref, self._ref)))

    def contains_focus(self) -> bool:
        """Whether the keyboard focus is on this element *or inside it*.

        The other honest reading of "did it get focus", and the one a caller
        must justify before acting on: everything that contains the focused
        control also contains the focus, up to the application itself, and
        none of those can take a keystroke.  `desktop_io.fill` accepts it
        only for the control roles measured to hand their focus to a part of
        themselves.

        Still unmeasured: whether an AXComboBox delegates its focus to an
        inner AXTextField the way a Win32 ComboBox does.  If it does not,
        macOS simply never has a use for the delegating case - the containers
        answer here regardless, and that half is measured (TextEdit, macOS
        26.6.2: the AXScrollArea and AXWindow above a focused AXTextArea).

        The focused element is read once and walked up from, rather than
        calling has_focus() first: every accessibility read is a round trip
        into the other application, answered on *its* main thread, so the
        count of them is what this costs.
        """
        element = focused_element()
        for _ in range(FOCUS_ANCESTOR_LIMIT + 1):
            if not isinstance(element, UIElement):
                return False
            if bool(AS.CFEqual(element._ref, self._ref)):
                return True
            element = element.parent()
        return False

    def set_value(self, value: str) -> bool:
        """Write AXValue (the macOS counterpart of the Windows Value pattern).

        **Frequently does nothing, silently.** Measured against a plain
        `<input type=text>` in Safari - no framework in the way - the write
        returned without error and the field stayed empty.  It is here for
        completeness and for the applications where it does work; use
        `desktop_io.fill.set_text()`, which pastes, falls back to typing, and
        reads the value back either way.
        """
        self.set_attribute_value("AXValue", "string", value)
        return self.get_attribute_value("AXValue") == value

    def get_parameterized_attribute_value(self, name: str, type_name: str, value):
        """Read an attribute that takes an argument (AXStringForRange, ...).

        The caret vocabulary is all parameterized: AXLineForIndex turns an
        offset into a line number, AXRangeForLine turns that back into a range,
        AXStringForRange turns a range into text.
        """
        err, out = _ax(AS.AXUIElementCopyParameterizedAttributeValue, 
            self._ref, name, _to_ax(type_name, value), None)
        return _from_ax(out) if err == 0 else None

    # -- text layer ---------------------------------------------------------

    def get_selection(self) -> str | None:
        """The selected text inside this element, or None.

        "" is a real answer - a caret with nothing selected - and is not None.
        """
        value = self.get_attribute_value("AXSelectedText")
        return value if isinstance(value, str) else None

    def get_text(self) -> str | None:
        """This element's whole text content.

        AXValue where the element has one (fields, text areas), and otherwise
        the text of its leaf descendants joined by newline: web content puts a
        <pre>'s or a paragraph's text in child AXStaticText nodes and leaves
        the container's own AXValue empty, so reading AXValue alone reports
        nothing for exactly the elements a log or an error line lives in.

        Leaves only, because WebKit nests an AXStaticText inside the
        AXStaticText of a label and counting both doubles every string.
        """
        value = self.get_attribute_value("AXValue")
        if isinstance(value, str) and value:
            return value

        parts = []

        def collect(element, depth):
            children = element.children()
            if not children:
                text = element.get_attribute_value("AXValue")
                if isinstance(text, str) and text and (not parts or parts[-1] != text):
                    parts.append(text)
                return
            if depth < _TEXT_MAX_DEPTH:
                for child in children:
                    collect(child, depth + 1)

        collect(self, 0)
        return "\n".join(parts) if parts else (value if isinstance(value, str) else None)

    def get_rect(self) -> tuple | None:
        """This element's screen rectangle as (x, y, w, h), or None.

        Two attribute reads where `describe()` makes eight, for the callers
        that want a place and nothing else - placing a popup beside the
        focused control, checking that a caret rectangle is not a lie.
        """
        position = self.get_attribute_value("AXPosition")
        size = self.get_attribute_value("AXSize")
        if isinstance(position, tuple) and isinstance(size, tuple):
            return (position[0], position[1], size[0], size[1])
        return None

    def get_coordinate_scale(self) -> float:
        """Screen units per logical unit: always 1.0 here.

        AX rectangles are in points, and a point is a point on a Retina
        display exactly as on any other - the backing scale never reaches
        this API. `desktop_io.anchor` asks because its Windows twin has a
        different answer, where the same call reports physical pixels and a
        one-line field on a 200% display measures 112 of them.
        """
        return 1.0

    def get_caret_rect(self) -> tuple | None:
        """The text insertion point's screen rectangle, or None.

        `AXSelectedTextRange` gives the caret its character offset and
        `AXBoundsForRange` turns a range there into a rectangle: the pair an
        IME places its candidate window with.

        **The character at the caret is asked first, and the insertion point
        second.**  Both name the same place - a length of one starts where a
        length of zero sits - and the character is the one applications get
        right.  Checked against the bounds of the caret's own line, which is
        the truth an answer has to agree with:

            app             len 0      len 1      the line
            iTerm2          y=425      y=425      y=425
            Terminal.app    CGRectZero y=649      y=649
            TextEdit        y=399      y=413      y=413   <- len 0 is a
            (its find field)y=362      y=362      y=362      whole line high

        Four elements, and the zero-length range is wrong or absent on two of
        them while the character agrees every time.  TextEdit's is the one
        that shows on screen: a balloon placed under a caret reported a line
        too high lands on top of the line being typed.

        The character's width is whatever it occupies - a newline runs to the
        end of the line - which costs nothing, placement using the left edge
        and the height.

        A caret past the last character has no character to bound.  The
        character *before* it does, and says more than the insertion point
        does: the caret is at that character's trailing edge - or at the
        start of the line below it, when that character is a newline.  That
        last case is TextEdit at the end of a document, where every other
        answer names the line the newline is on and the caret is on the empty
        line under it:

            AXBoundsForRange(63, 0)  (101, 497, 0, 14)     <- a line too high
            AXBoundsForRange(62, 1)  (101, 497, 576, 14)   <- the newline
            the caret's line         (101, 497, 576, 14)   <- agrees, wrongly
            where the caret is       (101, 511, 0, 14)

        The insertion point is the last resort, with its y and height taken
        from the caret's line where that can be had.

        **Reported as the element gives it, lies included**, except that a
        rectangle with no height is not an answer and the other spelling is
        tried instead.  Measured in VS Code (Electron): both answer
        (0, 1112, 0, 0) for an element whose own frame is
        (1275, 981, 409, 40) - CGRectZero, flipped - and the first of them
        comes back for the log to show.  Judging *that* is
        `desktop_io.anchor`'s job, so the rule is one rule and can be tested
        without an application to be wrong.
        """
        selection = self.get_attribute_value("AXSelectedTextRange")
        if not isinstance(selection, tuple):
            return None
        location = selection[0]
        refused = None
        for length in (1, 0):
            rect = self.get_parameterized_attribute_value(
                "AXBoundsForRange", "range", (location, length))
            if not isinstance(rect, tuple) or len(rect) != 4:
                continue
            if rect[3] <= 0:
                # Kept so the caller can log what was actually said. "Said
                # nothing" and "said a rectangle with no height" are different
                # applications behaving differently, and the log is where that
                # difference gets noticed.
                refused = refused or rect
                continue
            if length == 1:
                return rect
            trailing = self._after_the_last_character(location)
            if trailing is not None:
                return trailing
            line = self._caret_line_rect(location)
            return (rect[0], line[1], rect[2], line[3]) if line else rect
        # No line lookup here: reaching this means AXBoundsForRange answered
        # uselessly or not at all, and the line is asked through the same
        # attribute. Three more round trips into an application that has
        # already said nothing, on the key hook's clock, for nothing.
        #
        # The marker API is a different attribute and a different
        # implementation, which is exactly why it is worth the two round
        # trips: in a Gmail compose body it answers (142, 413, 0, 14) for an
        # element at (107, 341, 512, 295) where AXBoundsForRange answers
        # CGRectZero to both spellings.
        return self._caret_marker_rect() or refused

    def _caret_marker_rect(self) -> tuple | None:
        """The caret through Chromium's and WebKit's own text API, or None.

        Those two carry a second text interface keyed on opaque "text
        markers", and it is implemented where `AXBoundsForRange` is not.  It
        is asked only as a fallback: on a native control the first road works
        and this one costs two more cross-process round trips.

        **An empty range degenerates to the element itself** - VS Code's
        editor being the case, its input proxy carrying no text - and that is
        reported as given, like every other answer here.  Refusing it is
        `desktop_io.anchor.usable_caret`'s, which refuses the same shape
        from `AXBoundsForRange` (Excel's grid answers that way) and would
        have to agree with itself about both.
        """
        err, marker_range = _ax(AS.AXUIElementCopyAttributeValue, 
            self._ref, "AXSelectedTextMarkerRange", None)
        if err != 0 or marker_range is None:
            return None
        err, bounds = _ax(AS.AXUIElementCopyParameterizedAttributeValue, 
            self._ref, "AXBoundsForTextMarkerRange", marker_range, None)
        if err != 0:
            return None
        rect = _from_ax(bounds)
        if not isinstance(rect, tuple) or len(rect) != 4 or rect[3] <= 0:
            return None
        return rect

    def describe_caret(self) -> list:
        """Every way of asking where the caret is, and what each answered.

        For `ReportCaretAnchor`, which has to say *why* a popup went where it
        did - and the why is always which spelling of the question this
        particular application chose to answer.
        """
        selection = self.get_attribute_value("AXSelectedTextRange")
        rows = [("AXSelectedTextRange", selection),
                ("AXNumberOfCharacters",
                 self.get_attribute_value("AXNumberOfCharacters"))]
        if not isinstance(selection, tuple):
            return rows
        for length in (1, 0):
            rows.append((f"AXBoundsForRange(caret, {length})",
                         self.get_parameterized_attribute_value(
                             "AXBoundsForRange", "range",
                             (selection[0], length))))
        rows.append(("bounds of the caret's line",
                     self._caret_line_rect(selection[0])))
        rows.append(("AXBoundsForTextMarkerRange (the marker API)",
                     self._caret_marker_rect()))
        return rows

    def _after_the_last_character(self, location: int) -> tuple | None:
        """Where a caret past the end of the text is, or None.

        Read from the character before it, which is the only one there is to
        ask.  A newline is the case worth the extra round trip: the caret is
        then on the line *below* the one that character is on, at its start,
        and nothing else in the AX vocabulary says so.

        Without the text - `AXStringForRange` is not universal - the trailing
        edge is used for everything, which is right except after a newline,
        where it gives the correct line and the far end of it.
        """
        if location <= 0:
            return None
        previous = self.get_parameterized_attribute_value(
            "AXBoundsForRange", "range", (location - 1, 1))
        if not isinstance(previous, tuple) or len(previous) != 4 \
                or previous[3] <= 0:
            return None
        text = self.get_parameterized_attribute_value(
            "AXStringForRange", "range", (location - 1, 1))
        if text in ("\n", "\r", "\r\n", "\u2028", "\u2029"):
            line = self._caret_line_rect(location)
            return ((line[0] if line else previous[0]),
                    previous[1] + previous[3], 0.0, previous[3])
        return (previous[0] + previous[2], previous[1], 0.0, previous[3])

    def _caret_line_rect(self, location: int) -> tuple | None:
        """The bounds of the line a character offset is on, or None."""
        line = self.get_parameterized_attribute_value(
            "AXLineForIndex", "int", location)
        if line is None:
            return None
        line_range = self.get_parameterized_attribute_value(
            "AXRangeForLine", "int", line)
        if not isinstance(line_range, tuple):
            return None
        rect = self.get_parameterized_attribute_value(
            "AXBoundsForRange", "range", line_range)
        if isinstance(rect, tuple) and len(rect) == 4 and rect[3] > 0:
            return rect
        return None

    def get_line_at_caret(self) -> str | None:
        """The line the caret is on, without the user selecting anything.

        The cheapest read in the text layer: one keystroke in the app that
        already has focus, no pointer and no selection (doc/dev/
        ai-integration.md §6).  None when the element has no caret.
        """
        selection = self.get_attribute_value("AXSelectedTextRange")
        if not isinstance(selection, tuple):
            return None
        line = self.get_parameterized_attribute_value(
            "AXLineForIndex", "int", selection[0])
        if line is None:
            return None
        line_range = self.get_parameterized_attribute_value(
            "AXRangeForLine", "int", line)
        if not isinstance(line_range, tuple):
            return None
        text = self.get_parameterized_attribute_value(
            "AXStringForRange", "range", line_range)
        return text if isinstance(text, str) else None

    def parent(self) -> "UIElement | None":
        """The AX parent element (the same shape the Windows UIElement's
        control-view parent() walk gives - doc/configuration.md)."""
        parent = self.get_attribute_value("AXParent")
        return parent if isinstance(parent, UIElement) else None

    def children(self) -> list["UIElement"]:
        """The AX child elements (empty for a leaf, or for an element whose
        application has not built its accessibility tree - see
        `set_manual_accessibility`)."""
        children = self.get_attribute_value("AXChildren")
        if not isinstance(children, list):
            return []
        return [c for c in children if isinstance(c, UIElement)]

    def same_element(self, other) -> bool | None:
        """Whether `other` is this same element - by CFEqual, which survives
        the element's title changing and tells two same-titled windows apart
        (issue #180). A local comparison: the application is asked nothing.

        Use this, not `==`. Two reads of one element are two Python objects,
        so `==` - plain object identity - answers False for the same element;
        it is not redefined because it could not say "cannot tell" (None),
        has no hash to match on Windows, and would have to ask the
        application, which `==` should never do.
        """
        ref = getattr(other, "_ref", None)
        if ref is None:
            return None
        try:
            return bool(AS.CFEqual(self._ref, ref))
        except Exception:
            return None

    def identity_key(self):
        """A hashable identity, for the DAG dedupe in desktop_io.uitree.

        AX element refs hash and compare by CFEqual, so the same table cell
        reached through its row and through its column collapses to one node.
        (`is` does not work here: each read builds a fresh Python proxy.)
        """
        return self._ref

    def describe(self) -> dict:
        """The portable projection consumed by desktop_io.uitree.UINode.

        One AXUIElementCopyMultipleAttributeValues call rather than eight
        AXUIElementCopyAttributeValue calls: same answers (verified node for
        node on a live page), a little over twice as fast, and the saving is
        per node over a whole tree.  Attributes the element does not have come
        back as an AX error value, which _from_ax renders as None.
        """
        return self._project(self._read_batch(_DESCRIBE_ATTRS))

    def describe_and_parent(self) -> tuple[dict, "UIElement | None"]:
        """describe() and the AX parent, from the same one batched call.

        What desktop_io.uitree reads for every node of a walk, so UINode's
        parent carries AXParent's meaning. Measured 2026-11-07: AXParent in
        the batch costs ~0.003 ms a node, against ~0.03-0.06 ms as a read of
        its own (discussion #92).
        """
        got = self._read_batch(_DESCRIBE_ATTRS + ["AXParent"])
        parent = got.get("AXParent")
        return (self._project(got),
                parent if isinstance(parent, UIElement) else None)

    def _read_batch(self, attrs: list) -> dict:
        err, values = _ax(AS.AXUIElementCopyMultipleAttributeValues,
            self._ref, attrs, 0, None)
        if err != 0 or values is None:
            return {}
        return dict(zip(attrs, [_from_ax(v) for v in values]))

    @staticmethod
    def _project(got: dict) -> dict:
        position, size = got.get("AXPosition"), got.get("AXSize")
        rect = None
        if isinstance(position, tuple) and isinstance(size, tuple):
            rect = (position[0], position[1], size[0], size[1])

        role = got.get("AXRole")
        value = got.get("AXValue")
        if not isinstance(value, (str, int, float, bool)):
            # AXValue is an element on some containers; not content.
            value = None
        elif role == "AXHeading":
            # A heading's AXValue is its *level* - "2" for an <h2> - not its
            # text.  Reporting it as content puts a stray number in the middle
            # of every heading read, which is how this was found: a dialog
            # title came back as "Approve this item? 2 Approve this item?".
            # The level is still there for anyone who wants it, on .element.
            value = None

        # AXTitle is the label; AXDescription is what an unlabelled control
        # (an icon button) offers instead; AXHelp is the tooltip, the last
        # thing left before an element has no name at all.  Content stays out
        # of all three - it is `value`.  Which one answered is reported as
        # `name_source`, because it decides what an action can do with it: a
        # title is a label the user can see, a description is one only
        # assistive tech sees, and a tooltip may say something else entirely.
        name, name_source = _first_name(
            ("label", got.get("AXTitle")),
            ("description", got.get("AXDescription")),
            ("help", got.get("AXHelp")),
        )
        return {
            "role": got.get("AXRole"),
            "name": name,
            "name_source": name_source,
            "value": value,
            # The DOM id in web content, AXIdentifier in native AppKit UI.
            "identifier": got.get("AXDOMIdentifier") or got.get("AXIdentifier"),
            "rect": rect,
        }

    def set_manual_accessibility(self, enable: bool = True) -> None:
        """Ask a Chromium-based application to build its accessibility tree.

        Call on an *application* element.  Chrome, Edge and Electron apps (VS
        Code, Slack, Discord) ship their accessibility tree switched off and
        build it only once an assistive client asks.  Until then the
        application exposes its menu bar and a window whose subtree is browser
        chrome only - measured on Chrome 2026-08-06, a loaded page was 59
        nodes with no form, no table and no page text - which reads like an
        app that has no accessible content rather than one waiting to be
        asked.  With it on, the same window was 119 nodes and every field
        addressable by its DOM id.

        Two attributes, because the apps disagree about which one they honour:
        `AXManualAccessibility` is Chromium's targeted opt-in, and Chrome
        ignores it - only `AXEnhancedUserInterface` moved it.  That one is the
        blunter signal ("an assistive client is present"), and some apps change
        behaviour when they see it: VS Code switches the editor to its
        screen-reader-optimised rendering.  So this is an explicit call and
        never something a walk does on its own.

        **Switching it off does not put the tree back - in Chrome.**  Measured
        again on 2026-08-31: six minutes after `set_manual_accessibility(False)`
        Chrome was still exposing the page, and an earlier note here that it
        returned to 59 nodes did not reproduce.  What the flag does reverse
        there is whether a *press* into that content is live - on VS Code,
        eight presses with it unset moved nothing and four with it set all
        worked - so for a browser this is a switch on acting, and close to a
        one-way door on reading.

        **Electron does put it back.**  Measured 2026-09-13 on a VS Code
        started with a throwaway profile, so the switch had never been touched:
        13 nodes and no web area; unchanged after four walks and a focus read;
        the document appeared 3 seconds after writing True; and one second
        after writing False the web area was gone again.  So the one-way door
        is a Chrome property, not a Chromium one, and on Electron a hand-back
        costs the next reader the whole document.

        **Only `AXEnhancedUserInterface` reads back.**  Same run: a write to it
        is reflected exactly, on Chrome and on Electron, while
        `AXManualAccessibility` still read False on VS Code however often it
        was written - and Chrome does not advertise it at all.  That is why
        `get_manual_accessibility()` reads only the one.

        **The tree is not built by this alone.**  A freshly started Electron
        application exposes 13 nodes and no web area, and stays there however
        often it is walked; one `MacFocusProvider.get_focus()` takes it to
        443.  So Keyhac's own key hook has been turning it on as a side effect
        of focus tracking all along, one keystroke before anything else could
        ask - which is why "is the flag needed in order to read?" measures as
        no on a running system and yes on a fresh one.

        The screen-reader rendering above is the author's observation and is
        left standing; it did not show up in the accessibility tree when
        looked for on 2026-08-31 (no notification, no element added or
        removed), which is not the same as not happening.

        Native Cocoa apps ignore both.
        """
        for attribute in ("AXManualAccessibility", "AXEnhancedUserInterface"):
            try:
                self.set_attribute_value(attribute, "bool", bool(enable))
            except Exception:
                # Not every app advertises both; setting an absent one is a
                # no-op error, not a reason to skip the other.
                pass

    def get_manual_accessibility(self) -> bool | None:
        """Whether this application has been asked to expose its content.

        Call on an *application* element.  Only `AXEnhancedUserInterface`
        answers: measured 2026-09-13, a write to it reads back exactly on both
        Chrome and an Electron application, while `AXManualAccessibility` still
        reads False on Electron however often it is written, and Chrome does
        not have the attribute at all.

        A False here is not on its own "needs asking" - every Cocoa
        application advertises the attribute, so a native one that was never
        going to build a web tree reads False too.  `is_chromium_application()`
        is the half that says whether the question applies.

        Returns:
            What the application reports, or None when the attribute cannot be
            read at all.
        """
        err, value = _ax(AS.AXUIElementCopyAttributeValue, 
            self._ref, "AXEnhancedUserInterface", None)
        return bool(value) if err == 0 else None

    def is_chromium_application(self) -> bool:
        """Whether this application's content lives in a Chromium renderer.

        Asked of the bundle rather than of the accessibility tree, because the
        tree is exactly what is missing when the question matters.  A Chromium
        application that has not been asked exposes **no web area at all** -
        measured 2026-09-13, a fresh Chrome showing a loaded Wikipedia page was
        37 nodes with zero web areas at any depth, and a fresh Electron
        application 13 - which by shape is indistinguishable from a native
        window that simply has no web content.

        AX cannot answer it either: every Cocoa application advertises
        `AXEnhancedUserInterface`, and `AXManualAccessibility` is advertised by
        Electron but not by Chrome, so asking the tree would miss the browsers
        the question is mostly about.

        What both families do have is a separate renderer process, whose helper
        bundle names them - Chromium browsers keep it inside their versioned
        framework, Electron beside it.

        Returns:
            True for Chrome, Edge, Brave, VS Code, Slack, Claude and the rest;
            False for a native application, and for anything whose bundle
            cannot be found.
        """
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(
            _pid_of(self._ref))
        url = app.bundleURL() if app else None
        return _ships_a_renderer(str(url.path())) if url else False

    def get_action_names(self) -> list[str]:
        err, names = _ax(AS.AXUIElementCopyActionNames, self._ref, None)
        return [str(n) for n in names] if err == 0 and names else []

    def perform_action(self, name: str) -> bool:
        """Run an action, and report whether the OS accepted it.

        The result used to be discarded, which made a press on an element that
        had gone away indistinguishable from one that worked - the silent
        wrong thing §3.7 exists to refuse. Windows already returned a bool
        here; now both do.
        """
        return _ax(AS.AXUIElementPerformAction, self._ref, name) == 0

    def is_stale(self) -> bool:
        """True when the element this reference points at no longer exists.

        Asked with the cheapest possible read: AX answers
        kAXErrorInvalidUIElement for a reference whose element is gone, and
        that is a different error from "this element has no AXRole", so a
        control that simply lacks the attribute is not mistaken for a dead one.

        A fact, not a policy - `desktop_io.uitree.StaleElement` is raised by
        the layer that decides what to do about it.
        """
        err, _ = _ax(AS.AXUIElementCopyAttributeValue, self._ref, "AXRole", None)
        return err == AS.kAXErrorInvalidUIElement

    def role(self) -> str | None:
        """Just the role, in one attribute read.

        `describe()` is a batched read of nine attributes; a walk that only
        wants to know whether an element is worth describing pays for eight it
        will not look at. Measured over a 4000-node tree: 588 ms describing
        every node against 346 ms reading the role first and describing only
        the ones that matter.

        lazydocs: ignore
        """
        return self.get_attribute_value("AXRole")

    def menu_bar(self) -> "UIElement | None":
        """The application's menu bar, from any element inside it.

        macOS hangs `AXMenuBar` off the *application* element, so this walks
        up to it first; on an element already at the top the walk stops
        immediately.

        lazydocs: ignore
        """
        current = self
        for _ in range(32):
            bar = current.get_attribute_value("AXMenuBar")
            if bar is not None:
                return bar
            parent = current.parent()
            if parent is None:
                return None
            current = parent
        return None

    @staticmethod
    def get_focused_application() -> "UIElement | None":
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        return UIElement(AS.AXUIElementCreateApplication(app.processIdentifier()))

    @staticmethod
    def element_at_point(x: float, y: float) -> "UIElement | None":
        """The element under a screen point, whichever application owns it.

        The other cheap entry into the text layer: the pointer is usually
        already over the line the user means, so this costs one keystroke and
        no selection.  Screen coordinates, top-left origin - the same
        convention as get_screen_frames() and a UINode's rect.
        """
        # Answered by whichever application owns the point - so with one of
        # Keyhac's own windows there (a balloon, the chooser) it would be AX
        # into our own process (issue #173). Asked of the window server first.
        if UIElement.own_window_at_point(x, y):
            return None
        err, element = _ax(AS.AXUIElementCopyElementAtPosition, 
            AS.AXUIElementCreateSystemWide(), x, y, None)
        return UIElement(element) if err == 0 and element else None

    @staticmethod
    def own_window_at_point(x: float, y: float) -> bool:
        """Whether the front-most window at a screen point is Keyhac's own.

        CoreGraphics' window list, front to back - the window server's
        answer, asking no application anything, so it is safe from any
        thread. A click's hit test asks this before anything else: a point
        under one of our windows is covered, and our windows do not exist to
        the element API (issue #173).
        """
        infos = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        for info in infos:
            bounds = info.get("kCGWindowBounds")
            if not bounds or not info.get("kCGWindowAlpha", 1):
                continue
            if (bounds["X"] <= x < bounds["X"] + bounds["Width"]
                    and bounds["Y"] <= y < bounds["Y"] + bounds["Height"]):
                return int(info.get("kCGWindowOwnerPID", 0)) == os.getpid()
        return False

    @staticmethod
    def get_running_applications() -> list[tuple[str, int]]:
        return [(str(a.localizedName()), int(a.processIdentifier()))
                for a in NSWorkspace.sharedWorkspace().runningApplications()]


    @staticmethod
    def get_screen_frames() -> list[tuple[float, float, float, float]]:
        """Screen frames in AX (top-left origin) coordinates, main first.

        Uses CoreGraphics, NOT NSScreen: this is called from ThreadedAction
        worker threads, and AppKit off the main thread crashes with SIGTRAP.
        CGDisplayBounds is thread-safe and already top-left-origin global."""
        err, displays, _count = Quartz.CGGetActiveDisplayList(16, None, None)
        if err != 0 or not displays:
            return []
        main_id = Quartz.CGMainDisplayID()
        frames = []
        for display in sorted(displays, key=lambda d: d != main_id):
            b = Quartz.CGDisplayBounds(display)
            frames.append((b.origin.x, b.origin.y, b.size.width, b.size.height))
        return frames

    @staticmethod
    def get_onscreen_window_pids() -> set[int]:
        """The processes that own a normal window on the screen now, via
        CGWindowList: one call, where asking each process over AX would be
        one round trip each.

        lazydocs: ignore
        """
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        return {int(w["kCGWindowOwnerPID"]) for w in wins
                if w.get("kCGWindowLayer", 0) == 0 and "kCGWindowOwnerPID" in w}

    @staticmethod
    def get_onscreen_window_frames() -> list[tuple[float, float, float, float]]:
        """Frames of all normal on-screen windows (AX top-left coords), via
        CGWindowList - far cheaper than per-app AX walks."""
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        frames = []
        for w in wins:
            if w.get("kCGWindowLayer", 0) != 0:
                continue
            b = w.get("kCGWindowBounds")
            if b:
                frames.append((b["X"], b["Y"], b["Width"], b["Height"]))
        return frames
