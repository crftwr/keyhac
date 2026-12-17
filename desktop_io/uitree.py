"""Portable traversal and search over the platform element trees.

`keyhac/platform/mac/uielement.py` and `keyhac/platform/win/uielement.py` each
expose one element in their own OS's vocabulary - AX attribute names on macOS,
UI Automation property names on Windows - and deliberately do not pretend to
share one (see the Windows module's docstring).  This module is the portable
layer that sits on top: it walks whatever those elements say their children
are, and projects each one onto the handful of facts that *do* mean the same
thing on both systems.

    role        AXRole            / ControlType
    name        AXTitle           / Name              (the label, not content)
    value       AXValue           / Value pattern     (the content)
    identifier  AXDOMIdentifier   / AutomationId      (stable id, when any)
    rect        AXPosition+AXSize / BoundingRectangle

Anything outside that projection is still reachable: every UINode carries the
platform element as `.element`, so a config can ask it for
"AXVisibleCharacterRange" or "FrameworkId" directly.

WHAT WALKING REAL TREES TAUGHT (measured 2026-08-06, macOS 15, Safari 18 on a
page with a search form, a 3-row result table and a modal):

- **It is a DAG, not a tree.** A table's cells are children of their AXRow
  *and* of their AXColumn - the same element, CFEqual-identical, reached twice.
  A naive recursion therefore reports every cell twice and doubles every
  extracted table.  So the walk reads an element once and puts the same node
  in every children list that holds it (`seen` below), and traversal - walk(),
  all_text, the dumps - shows a node once, under its OS parent (`_traverse`).
- **Depth alone is a bad budget.** The trivial page above needs depth 10 to
  reach a table cell, while VS Code emits 1543 nodes by depth 30.  So the
  default depth is generous and `max_nodes` is the real guard.
- **Truncation must be visible.** A tree that silently stopped at the cap reads
  exactly like a complete one, and the caller writes an action against half a
  page.  Hence UINode.truncated and a warning in format_tree().
"""

from __future__ import annotations

import contextlib
import fnmatch
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from keyhac.core.api_marks import preview


class StaleElement(Exception):
    """The element this node was read from no longer exists.

    **A `UINode` is a snapshot.** It records what an element was when the tree
    was walked; the screen moves on and the node does not notice. That is the
    contract on purpose - a node that quietly re-read itself would hide exactly
    the change an action's preconditions exist to catch.

    So the node has to say when it has gone stale, and say it in a way an
    action can act on. The distinction this exists for is the one §3.7 turns
    on:

    - `StaleElement` - *the screen moved*. Re-find the element and carry on, or
      stop and hand back to a human. The action is not wrong.
    - `FillFailed` / an empty search - *the selector is wrong*. The action was
      written against a screen that is not this one, and running it again will
      fail the same way.

    Before this existed both arrived as "element supports no press action",
    because a dead element reports no actions - true, and the least useful true
    thing to say.
    """

class Unresponsive(Exception):
    """The application did not answer within its time limit.

    Raised by any live read or act on another application's elements when
    that application is busy or hung - it has stopped answering accessibility
    requests, so the screen cannot be read right now.  A third answer beside
    the two `StaleElement` separates: not *the screen moved*, not *the
    selector is wrong*, but *nobody is answering*.

    Raised rather than read as "no value", because it ends the read it
    interrupts: a walk, a search or a text read stops at the first one
    instead of paying the time limit again on every element it had left.

    What to do with it:

    - Inside a wait (`ui.wait`, `wait_for`, the `until=` checks) nothing:
      waits treat it as "not yet" and ask again, so an application that
      recovers is found, and a `WaitTimeout` that follows says how many times
      it did not answer.
    - Anywhere else in `run()`, let it end the action, or catch it to retry
      later or report.  The traceback names it, which is the point.
    - In `starting()` or a plain function bound to a key, it ends that
      function and the key is still treated as handled.  Read the screen in
      `run()` instead.
    """


class _KeyEventBudget(threading.local):
    """At most one time limit spent per key event (issue #171).

    A key event's whole handling - deciding the focus, then running a bound
    function or an action's `starting()` - happens inside the keyboard hook,
    which the OS drops when it overruns.  Each call into a hung application
    costs its time limit, and `Unresponsive` ends only the read it
    interrupts; two separate reads in one key event would still pay twice.
    So the engine opens a budget around each key event, the platform spends
    it on the first timeout, and every call after that in the same event
    raises at once without asking anyone.
    """

    active = False
    spent = False


_key_event_budget = _KeyEventBudget()


@contextlib.contextmanager
def one_timeout_per_key_event():
    """Open a key event's budget. lazydocs: ignore"""
    previous = (_key_event_budget.active, _key_event_budget.spent)
    _key_event_budget.active, _key_event_budget.spent = True, False
    try:
        yield
    finally:
        _key_event_budget.active, _key_event_budget.spent = previous


def _refuse_if_budget_spent() -> None:
    """Raise at once if this key event already paid a time limit."""
    if _key_event_budget.active and _key_event_budget.spent:
        raise Unresponsive(
            "not asked: an application already failed to answer during this "
            "key event, and a key event may wait for at most one")


def _spend_budget() -> None:
    """Record that this key event has paid its time limit."""
    if _key_event_budget.active:
        _key_event_budget.spent = True


#: Depth bound.  Deep enough to reach table cells in web content (which sit at
#: about 10) without following an Electron tree to its bottom.
DEFAULT_MAX_DEPTH = 14

#: Node budget.  The guard that actually binds - see the module docstring.
DEFAULT_MAX_NODES = 1000


@dataclass
class UINode:
    """One element, projected onto the facts both platforms agree on.

    Every member is one of two kinds.  `find`, `find_all`, `reread`, the
    waits and the text layer read the live UI each time they are called, on
    the thread that calls them; `text`, `all_text`, `children`, `parent`,
    `walk` and `dump` are free reads of this snapshot, showing the screen as
    it was when the node was read.

    A snapshot is what one read captured: the root, everything below it the
    walk reached, and the chain of ancestors above it up to its window.  It
    does not change afterwards, and reading again (`reread`, `find`) builds a
    new one rather than updating this.  A walk takes time, so on a screen
    that moves while it runs, a snapshot may not match any single moment.

    Attributes:
        role: Control role - "AXTextField" (macOS) or "Edit" (Windows).  The
            OS's own name; match it with `role=` patterns, which accept the
            macOS names with or without their "AX" prefix.
        name: The element's label, not its content ("Query" for a field
            labelled Query).
        value: The element's content (what is typed into the field, "0"/"1" for
            a checkbox).
        name_source: Which attribute `name` came from - "label",
            "description", "help", or None when the element has no name.
            An icon-only button typically has no label and answers one of the
            other two; nothing at all means it can be addressed only by role
            and position.
        identifier: A stable identifier where the platform has one - the DOM id
            in web content, AXIdentifier in native macOS UI, AutomationId on
            Windows.  The best thing to address an element by when present,
            since it survives relabelling and localisation.
        rect: (x, y, w, h) in screen coordinates, or None.
        depth: Distance below the root the walk started from - negative for
            the ancestors above it.
        element: The platform UIElement, for anything outside this projection.
        children: Child nodes, in the platform's own order - the children the
            OS lists, all of them.  A table cell is a child of its row and of
            its column, so the same node can be in two lists; `walk()`,
            `find_all()`, `all_text` and the dumps still meet it once, under
            its `parent`.
        truncated: True when this node's children were cut off by max_depth or
            max_nodes - so a caller can tell "leaf" from "gave up here".  What
            is left is then the first children in the platform's order, or
            none at all.
    """

    role: str | None = None
    name: str | None = None
    #: Where `name` came from - "label" (AXTitle / UIA Name), "description"
    #: (AXDescription, what an unlabelled control offers instead), "help"
    #: (AXHelp / UIA HelpText, the tooltip), or None when there is no name.
    #: An icon-only button usually answers "description" or "help", and the
    #: difference matters: only "label" is words the user can actually see.
    name_source: str | None = None
    value: str | None = None
    identifier: str | None = None
    rect: tuple | None = None
    depth: int = 0
    element: Any = None
    children: list["UINode"] = field(default_factory=list)
    truncated: bool = False

    # Set when the platform's own sibling cap cut this node's children, to
    # the cap - Windows lists at most MAX_CHILDREN of them. A third bound,
    # besides max_depth and max_nodes, and the one no argument raises; the
    # node is also marked truncated. Private plumbing for the MCP truncation
    # message, not public shape, and not a dataclass field so it stays out of
    # __eq__ and repr.
    _children_capped = None

    # What `parent` returns. Not a dataclass field: with `children` it makes
    # a cycle, which __eq__ and repr would follow forever.
    _parent_node = None

    @property
    @preview
    def parent(self) -> "UINode | None":
        """The element this one belongs to, as the OS reported it.

        ```python
        field = ui.focused()
        group = field.parent.parent
        around = group.reread(max_depth=2)   # what is next to the field
        ```

        Part of the snapshot, like `children`: no read happens here, and every
        node has it filled in, the root of a walk and the shallow nodes of
        `ui.focused()` / `ui.node()` included - a snapshot carries the chain
        of ancestors up to its window.  Those ancestors are shallow: their
        `children` are not read (`truncated` is True), so look around one
        with `reread()`.

        The OS's answer, as `children` is - which means the two are not
        simply each other's inverse:

        - A table cell is in its row's `children` *and* its column's, but
          its parent is the row.
        - A container the OS leaves out of the children it lists can still be
          a parent - Electron's web content hangs from a scroll area that its
          own parent never lists.  Climbing from inside a web page can pass
          through such a node, which no walk downwards and no MCP ancestor
          path shows.
        - Under a `roles=` filter, the parent is the real one even when the
          filter did not report it.

        Returns:
            The parent, or None for a top-level window - or for an element
            the OS no longer gives a parent, because it is gone.
        """
        return self._parent_node

    @property
    def text(self) -> str:
        """This element's own label and content, as one string.

        Note `is not None`, not truthiness: an unchecked checkbox's value is 0
        and an empty field's is "", and both are facts an action needs.  This
        is the same trap "read before toggling" exists to avoid.
        """
        parts = [p for p in (self.name, self.value) if p is not None and p != ""]
        return " ".join(str(p) for p in parts)

    @property
    def all_text(self) -> str:
        """The text of this element and everything under it.

        What a table cell needs: web content puts the visible string in a child
        AXStaticText, so the cell's own `text` is empty and reading a results
        table off `.text` silently yields blank columns.

        Two kinds of repetition are dropped, both of them WebKit's doing: a
        child that merely restates its parent (a label's AXStaticText carrying
        the label again, a heading's child carrying the heading again), and an
        immediate repeat of the piece just emitted.  Repeats that are *not*
        adjacent survive on purpose - two cells of a row legitimately holding
        "37" are data, not noise.
        """
        out: list[str] = []
        #: What each node passes down as "its parent's pieces".
        passed: dict[int, list[str]] = {}
        for node, _level, under, _elsewhere in _traverse(self):
            parent_pieces = passed.get(id(under), []) if under else []
            pieces = [str(p) for p in (node.name, node.value)
                      if p is not None and p != ""]
            for piece in pieces:
                if piece in parent_pieces:
                    continue          # the child only echoes its parent
                if out and out[-1] == piece:
                    continue
                out.append(piece)
            passed[id(node)] = pieces or parent_pieces
        return " ".join(out)

    def __repr__(self):
        bits = [self.role or "?"]
        if self.name:
            bits.append(f"name={self.name!r}")
        if self.identifier:
            bits.append(f"id={self.identifier!r}")
        return f"UINode({' '.join(bits)})"

    # -- searching -----------------------------------------------------------
    #
    # Every method below reads the live UI, on the calling thread (issue
    # #173).  These used to dispatch to the event-loop thread, on a rule wider
    # than the reason for it: AX into *our own* process off the main thread
    # crashes, AX into another application does not (platform/base.py).
    # Keyhac's own windows never become nodes - `UI.node` refuses them - so
    # every node here is another application's, and a read from an action's
    # worker goes straight there. A hung target then stalls that worker and
    # nothing else, where it used to hold the thread the keyboard hook runs on.

    def find(self, max_depth: int = DEFAULT_MAX_DEPTH,
             max_nodes: int = DEFAULT_MAX_NODES, **criteria) -> "UINode | None":
        """The first element below this one matching `criteria`, or None.

        Reads the live UI at call time - this node's captured `children`
        play no part, so an old window node finds what is on screen *now*.

        What comes back is a node of *that* walk, not a bare handle, so its
        `children`, `walk()` and `all_text` are already filled in - reading a
        cell you just found needs no second call.  The subtree it carries is
        bounded by the same `max_depth`, counted from this node: something
        matched near the bottom of a default walk has little or nothing below
        it, and web content keeps its string one level down.  A table that
        reads as blank columns is that, and `table.reread()` is the fix rather
        than a deeper search for cells.
        None rather than an exception, because only the caller knows whether
        a missing element is a failed precondition or an expected absence -
        `wait_for` is the one that insists.

        Args:
            max_depth: Depth bound for the underlying walk.  Web content can
                nest controls deeper than the default; raise this before
                concluding an element is not there.
            max_nodes: Node budget for the underlying walk.
            **criteria: `role`, `name`, `value`, `identifier`, `text` and
                `predicate`; patterns are case-insensitive fnmatch with "|"
                alternation.
        """
        return find_element(self, max_depth=max_depth, max_nodes=max_nodes,
                            **criteria)

    def find_all(self, max_depth: int = DEFAULT_MAX_DEPTH,
                 max_nodes: int = DEFAULT_MAX_NODES,
                 **criteria) -> list["UINode"]:
        """Every element below this one matching `criteria`, in tree order.

        The same live read as `find`, and the same snapshot rule for what it
        hands back - each match carries its own subtree, bounded by this call's
        `max_depth`.

        A table's rows come back once each.  The tree is a DAG - a cell is a
        child of its row and of its column both - but the walk dedupes on
        element identity, so this is already handled; it only bites code that
        walks `children` by hand.

        Args:
            max_depth: Depth bound for the underlying walk.
            max_nodes: Node budget for the underlying walk.
            **criteria: As `find`.
        """
        return find_elements(self, max_depth=max_depth, max_nodes=max_nodes,
                             **criteria)

    def reread(self, max_depth: int = DEFAULT_MAX_DEPTH,
               max_nodes: int = DEFAULT_MAX_NODES,
               roles: str | None = None, prune=None) -> "UINode":
        """Read this subtree again, returning a fresh node.

        A UINode is a snapshot: the screen moves on, and nothing here notices.
        """
        return get_ui_tree(self, max_depth=max_depth, max_nodes=max_nodes,
                           roles=roles, prune=prune)

    def dump(self, max_value: int = 60) -> str:
        """This subtree as indented text - to read, and to hand to an AI agent.

        Prints the snapshot as held: a node from `ui.window()` or `ui.node()`
        has read nothing below itself yet, so `reread()` first.
        """
        return format_tree(self, max_value=max_value)

    # -- the text layer ------------------------------------------------------

    def read_text(self) -> str | None:
        """The whole text content, descending into child text nodes.

        Distinct from the `text` / `all_text` properties, which are free reads
        of the snapshot: this asks the application, and is what a terminal
        buffer or a document body needs.
        """
        return self._on_element("get_text")

    def line_at_caret(self) -> str | None:
        """The line the caret is on - no selection, no pointer."""
        return self._on_element("get_line_at_caret")

    def selection(self) -> str | None:
        """The selected text ("" is a real answer, meaning a bare caret)."""
        return self._on_element("get_selection")

    # -- acting --------------------------------------------------------------

    def press(self) -> None:
        """Press this element, by whichever action name the platform uses."""
        from keyhac.core.fill import press
        press(self)

    def focus(self, timeout: float = None) -> bool:
        """Give this element keyboard focus; True when it actually landed.

        Landing is not instant, so the ask is repeated for `timeout` seconds
        (`keyhac.core.fill.FOCUS_TIMEOUT` by default) before the answer is
        False.  Pass 0 to ask exactly once.

        Landed means on *this* element.  A container that merely holds the
        focused control - a group, a document, a window - answers False, since
        a keystroke sent on its word would go to whichever control inside it
        actually has the focus.  So does a control that hands its focus to a
        part of itself: a Windows combo box focuses its edit child, and that
        child is the thing to name.  `contains_focus()` tells the two apart.
        """
        from keyhac.core.fill import focus
        return focus(self, timeout)

    def has_focus(self) -> bool:
        """Whether the keyboard focus is on this element right now.

        A live read, not a fact about the snapshot: it asks the screen each
        time.  This is what `focus()` checks, and the two are worth separating
        when an action wants to know where the focus *is* without moving it.
        """
        probe = getattr(self.element, "has_focus", None)
        if probe is None:
            return False
        return bool(probe())

    def contains_focus(self) -> bool:
        """Whether the keyboard focus is on this element *or inside it*.

        The question to ask when `focus()` said False and the reason is not
        obvious.  Two cases answer True here and want opposite responses:

        - A control that hands its focus to a part of itself - a Windows combo
          box focuses its edit child, which is in the tree with an identifier
          of its own.  Write to the part, not to the control.
        - A container that merely holds the focused control - a group, a
          document, a window, up to the desktop.  Everything above the focused
          element answers True, so this alone never means "safe to type": the
          keystrokes would go to whichever control inside actually has it.

        Which of the two it is, the tree says; `UI.focused()` names the
        element that actually has the focus.
        """
        probe = getattr(self.element, "contains_focus", None)
        if probe is None:
            return False
        return bool(probe())

    def set_text(self, text: str, **options) -> str:
        """Write `text` into this field and prove it arrived.

        Returns the mechanism that worked; raises `FillFailed` when none did.
        Takes the same options as `keyhac.core.fill.set_text`.
        """
        from keyhac.core.fill import set_text
        return set_text(self, text, **options)

    def set_checked(self, checked: bool) -> bool:
        """Set a checkbox, reading it first. True when it pressed."""
        from keyhac.core.fill import set_checked
        return set_checked(self, checked)

    # -- waiting, scoped to this subtree -------------------------------------

    def wait_for(self, timeout: float = 10.0, message: str | None = None,
                 max_depth: int = DEFAULT_MAX_DEPTH,
                 max_nodes: int = DEFAULT_MAX_NODES, **criteria) -> "UINode":
        """Wait until an element matching `criteria` exists below this one.

        Args:
            timeout: Seconds before giving up.
            message: What was being waited for, for the timeout error.
            max_depth: Depth bound for the walk.  Every poll walks the tree
                again, so this is a cost bound as much as a reach bound.
            max_nodes: Node budget for the walk.
            **criteria: As `find`.
        """
        from keyhac.core.wait import wait_for_element
        return wait_for_element(self, timeout=timeout, message=message,
                                max_depth=max_depth, max_nodes=max_nodes,
                                **criteria)

    def wait_until_gone(self, timeout: float = 10.0,
                        message: str | None = None,
                        max_depth: int = DEFAULT_MAX_DEPTH,
                        max_nodes: int = DEFAULT_MAX_NODES,
                        **criteria) -> None:
        """Wait until nothing below this one matches `criteria`.

        A bound makes "gone" mean "not found within the bounds": an element
        deeper than `max_depth` counts as gone.

        Args:
            timeout: Seconds before giving up.
            message: What was being waited for, for the timeout error.
            max_depth: Depth bound for the walk.
            max_nodes: Node budget for the walk.
            **criteria: As `find`.
        """
        from keyhac.core.wait import wait_until_gone
        wait_until_gone(self, timeout=timeout, message=message,
                        max_depth=max_depth, max_nodes=max_nodes, **criteria)

    def wait_until_stable(self, quiet: float = 0.3, timeout: float = 10.0,
                          **bounds) -> None:
        """Wait until this subtree stops changing."""
        from keyhac.core.wait import wait_for_stable
        wait_for_stable(self, quiet=quiet, timeout=timeout, **bounds)

    def _on_element(self, method: str):
        call = getattr(self.element, method, None)
        if call is None:
            return None
        return call()


    def walk(self) -> Iterator["UINode"]:
        """This node and every descendant in the snapshot, depth first.

        A walk over what was captured, not what is on screen: it yields the
        nodes already held, asking the OS nothing.  On a node read with
        `max_depth=0` - which is what `ui.window()` and `ui.node()` return -
        that is this node alone.  `find_all()` is the one that searches the
        live tree; `reread().walk()` traverses a fresh capture.

        Each node comes once, even one that sits in two `children` lists - a
        table cell is in its row's and its column's - and it comes under its
        `parent`.  A node whose parent this walk does not reach comes under
        the first node that lists it, so `column.walk()` yields the column's
        cells.
        """
        for node, _level, _under, _elsewhere in _traverse(self):
            yield node


# -- traversal ----------------------------------------------------------------
#
# children are the OS's, so one node can sit in several children lists (a
# cell in its row's and its column's) and, with an application that reports
# a cycle, even below itself. Anything that goes over a snapshot shows each
# node once, at one place, decided by the snapshot alone - never by child
# order, which the OS does not promise:
#
#   under its parent, when the parent is part of this traversal and lists it;
#   otherwise under the first node that lists it.
#
# The second clause is what keeps a node from vanishing: a parent outside the
# traversal (column.walk(): the cells' rows are not below the column), a
# parent the OS reports but never lists the node under (Electron's root
# scroll area), and a parent that disagrees with the children it lists
# because the screen moved mid-walk all fall to it.


def _reachable(root: UINode) -> dict[int, UINode]:
    """Every node `root`'s children lead to, by id - itself included."""
    found: dict[int, UINode] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if id(node) in found:
            continue
        found[id(node)] = node
        stack.extend(node.children)
    return found


def _placed_under(child: UINode, node: UINode, reachable: dict) -> bool:
    home = getattr(child, "_parent_node", None)
    if home is node or home is None or id(home) not in reachable:
        return True
    return not any(listed is child for listed in home.children)


def _traverse(root: UINode):
    """Depth first, each node once: (node, level below `root`, the node it is
    shown under or None for the root, how many of its children are shown
    elsewhere)."""
    reachable = _reachable(root)
    done: set[int] = set()

    def visit(node, level, under):
        done.add(id(node))
        placed = [child for child in node.children
                  if _placed_under(child, node, reachable)]
        yield node, level, under, len(node.children) - len(placed)
        for child in placed:
            if id(child) not in done:
                yield from visit(child, level + 1, node)

    yield from visit(root, 0, None)
    # Only an application reporting a cycle leaves anything unplaced; such a
    # node still comes once, rather than not at all.
    for key, node in reachable.items():
        if key not in done:
            yield from visit(node, node.depth - root.depth, None)


def _describe(element) -> dict:
    """The projection for one element, from whichever platform it belongs to."""
    describe = getattr(element, "describe", None)
    return describe() if describe is not None else {}


def _children(element) -> list:
    children = getattr(element, "children", None)
    return children() if children is not None else []


def _identity(element):
    """A hashable identity for dedupe, or None when the platform has none.

    macOS AX element refs are CFEqual-comparable and hash accordingly, so the
    row/column double-listing collapses.  UI Automation's control view is a
    real tree and needs no dedupe, so its elements return None here rather
    than paying for GetRuntimeId on every node.
    """
    key = getattr(element, "identity_key", None)
    return key() if key is not None else None


def get_ui_tree(root, max_depth: int = DEFAULT_MAX_DEPTH,
                max_nodes: int = DEFAULT_MAX_NODES,
                roles: str | None = None,
                prune: Callable[[UINode], bool] | None = None) -> UINode:
    """Read `root` and its descendants into UINodes.

    Args:
        root: A platform UIElement (`keymap.focus.element`, or an application
            element) - or a UINode, whose `.element` is used.
        max_depth: How far below `root` to descend.
        max_nodes: Stop after this many nodes.  The node where it stopped is
            marked `truncated`.
        roles: Role pattern; when given, only matching elements are *reported*
            (the walk still descends through the others, since a table's cells
            live under rows that may not match).
        prune: Called with each node; return True to skip its subtree.  The
            cheap way to keep a walk out of an area known to be huge.

    Returns:
        The root UINode, with `.children` populated.
    """
    root_element = root.element if isinstance(root, UINode) else root
    budget = [max_nodes]
    #: Every node built, reported or not, by identity - where a node's OS
    #: parent is looked up once the walk is done.
    seen: dict = {}
    #: (node, its OS parent element), from platforms that report one.
    reported_parents: list = []

    def build(element, depth: int, walk_parent) -> UINode:
        identity = _identity(element)
        if identity is not None and identity in seen:
            # Reached again - a cell through its column after its row. The
            # same node goes into this children list too: read once, budget
            # spent once, not descended into again.
            return seen[identity]
        described, parent_element = _describe_and_parent(element)
        node = UINode(depth=depth, element=element, **described)
        if identity is not None:
            seen[identity] = node
        # The walk's edge, which is the OS's parent where the platform has
        # no cheaper way to say (UI Automation's control view is a tree).
        node._parent_node = walk_parent
        if parent_element is not None:
            reported_parents.append((node, parent_element))
        budget[0] -= 1
        if prune is not None and prune(node):
            node.truncated = True
            return node
        if depth >= max_depth:
            # Only a real cut, not a leaf that happens to sit at the bound.
            node.truncated = bool(_children(element))
            return node
        children = _children(element)
        capped = getattr(element, "_children_capped", None)
        if capped:
            node._children_capped = capped
            node.truncated = True
        listed: set[int] = set()
        for child in children:
            if budget[0] <= 0:
                node.truncated = True
                break
            built = build(child, depth + 1, node)
            if roles is None or match_role(built.role, roles):
                adopting = [built]
            else:
                # Not reported, but its matching descendants still are, so a
                # roles= filter cannot lose a cell by way of its row.  The
                # unreported node stays their parent: it is the real one.
                adopting = built.children
            # Once per list: hoisting through a row and a column both would
            # otherwise put the same cell's text in one list twice.
            for adopted in adopting:
                if id(adopted) not in listed:
                    listed.add(id(adopted))
                    node.children.append(adopted)
        return node

    tree = build(root_element, 0, None)

    # Parents by the OS's answer, now that every node the walk will build
    # exists - a cell reached through its column first still finds its row.
    root_parent = None
    for node, parent_element in reported_parents:
        if node is tree:
            root_parent = parent_element
            continue
        found = seen.get(_identity(parent_element))
        node._parent_node = found if found is not None else _ancestors(
            parent_element, seen, node.depth - 1)
    if root_parent is None and not reported_parents:
        root_parent = _parent_element(root_element)
    tree._parent_node = (_ancestors(root_parent, seen, -1)
                         if root_parent is not None else None)
    return tree


#: How far a parent chain is followed: past the depth of any real window
#: (VS Code's deepest is under 40), and a stop for a cycle.
ANCESTOR_LIMIT = 64


def _describe_and_parent(element) -> tuple[dict, Any]:
    """The projection, and the OS parent where the platform reads both in one
    call (macOS); (projection, None) elsewhere."""
    both = getattr(element, "describe_and_parent", None)
    if both is not None:
        return both()
    return _describe(element), None


def _parent_element(element):
    parent = getattr(element, "parent", None)
    if parent is None:
        return None
    try:
        return parent()
    except Exception:
        return None


def _ancestors(element, seen: dict, depth: int) -> UINode | None:
    """Shallow nodes for `element` and the chain above it, up to a node the
    snapshot already holds or to the top-level window.

    The topmost element - the application on macOS, the desktop on Windows,
    the one with no parent of its own - is left out, so a top-level window's
    parent is None on both.  Returns the node for `element`, linked upwards.
    """
    chain: list[UINode] = []
    link = None
    for _ in range(ANCESTOR_LIMIT):
        if element is None:
            break
        known = seen.get(_identity(element))
        if known is not None:
            link = known
            break
        described, above = _describe_and_parent(element)
        if above is None:
            above = _parent_element(element)
        if above is None:
            break                       # the topmost: not part of the chain
        node = UINode(depth=depth, element=element, truncated=True,
                      **described)
        if chain:
            chain[-1]._parent_node = node
        chain.append(node)
        element, depth = above, depth - 1
    if not chain:
        return link
    chain[-1]._parent_node = link
    return chain[0]


def find_elements(root, role: str | None = None, name: str | None = None,
                  value: str | None = None, identifier: str | None = None,
                  text: str | None = None,
                  predicate: Callable[[UINode], bool] | None = None,
                  max_depth: int = DEFAULT_MAX_DEPTH,
                  max_nodes: int = DEFAULT_MAX_NODES) -> list[UINode]:
    """Every element under `root` matching all the given patterns.

    Patterns are case-insensitive fnmatch with "|" alternation, the same
    matching `define_keytable(app=...)` uses.  `text` matches against label and
    content together, which is usually what "find the Search button" means when
    you do not know whether the app puts its caption in the name or the value.

    Args:
        root: Platform UIElement or UINode to search below.
        role: Role pattern ("Button", "AXTextField", "Edit|Text").
        name: Label pattern.
        value: Content pattern.
        identifier: DOM id / AutomationId pattern - the most stable when the
            application offers one.
        text: Pattern matched against label and content together.
        predicate: Extra filter called with the candidate UINode.
        max_depth: Depth bound for the underlying walk.
        max_nodes: Node budget for the underlying walk.

    A match is a node of the walk this call made, not a bare handle: see
    `UINode.find` for what that means for reading it.

    Returns:
        Matching nodes in tree order.  Empty when nothing matched - callers
        that need an element should say so themselves, since "the UI changed"
        must stop the action rather than proceed on a guess.
    """
    tree = get_ui_tree(root, max_depth=max_depth, max_nodes=max_nodes)
    return _matching(tree, role=role, name=name, value=value,
                     identifier=identifier, text=text, predicate=predicate)


def _matching(tree: UINode, role=None, name=None, value=None, identifier=None,
              text=None, predicate=None) -> list[UINode]:
    """The nodes of an already-walked `tree` that `find_elements` would match.

    Private, and split out so the MCP `find_elements` tool can search a tree
    it walked itself - keeping the walk's truncation marks, which a no-match
    reply needs (issue #151) - without a second walk and without the public
    stats parameter doc/dev/next-major.md holds back.
    """
    out = []
    for node in tree.walk():
        if role is not None and not match_role(node.role, role):
            continue
        if name is not None and not match_pattern(node.name, name):
            continue
        if value is not None and not match_pattern(node.value, value):
            continue
        if identifier is not None and not match_pattern(node.identifier, identifier):
            continue
        if text is not None and not match_pattern(node.text, text):
            continue
        if predicate is not None and not predicate(node):
            continue
        out.append(node)
    return out


def find_element(root, **kwargs) -> UINode | None:
    """The first match of `find_elements`, or None.

    Takes the same arguments.  Returning None rather than raising is
    deliberate: the caller is the one that knows whether a missing element is a
    failed precondition or an expected absence.
    """
    matches = find_elements(root, **kwargs)
    return matches[0] if matches else None


def format_tree(node: UINode, indent: int = 0, max_value: int = 60) -> str:
    """The tree as indented text - for reading, and for handing to an AI agent.

    Deliberately terse: this is what gets pasted into a conversation while an
    action is being written, and a page's worth of it has to stay readable.
    """
    lines = []
    for current, level, _under, elsewhere in _traverse(node):
        prefix = "  " * (level + indent)
        lines.append(prefix + _node_line(current, max_value))
        if elsewhere:
            lines.append(prefix + "  " + _elsewhere_line(elsewhere))
    return "\n".join(lines)


def _elsewhere_line(count: int) -> str:
    """Stands for the children a dump shows under their own parent instead -
    a column's cells, printed once, under their rows."""
    noun = "child" if count == 1 else "children"
    return f"… {count} more {noun}, shown under their own parent"


def _node_line(node: UINode, max_value: int = 60) -> str:
    """One node as `format_tree` prints it, without the indent."""
    bits = [node.role or "?"]
    if node.identifier:
        bits.append(f"#{node.identifier}")
    if node.name:
        bits.append(repr(node.name))
    if node.value is not None and node.value != "":
        value = str(node.value).replace("\n", "\\n")
        if len(value) > max_value:
            value = value[:max_value] + "…"
        bits.append(f"= {value!r}")
    if node.truncated:
        bits.append("… (truncated)")
    return " ".join(bits)


def collapsed_tree(node: UINode, run: int = 6, keep: int = 2,
                   max_value: int = 60) -> tuple[str, int]:
    """`format_tree`, with long runs of same-role siblings shortened, and how many
    nodes that left out.

    A run of `run` or more siblings of one role prints its first `keep` whole,
    because those show the shape a selector needs, and then one line with the
    count. A data table is mostly this, and it is what uses up a reply before the
    controls after it are reached (issue #67).

    All of it comes from one read, so what is shown is one moment of the screen,
    which paging through a tree read again per page could not promise.
    """
    lines = []
    hidden = 0
    reachable = _reachable(node)
    done: set[int] = set()

    def emit(current: UINode, level: int) -> None:
        nonlocal hidden
        if id(current) in done:
            return                  # a cycle the application reported
        done.add(id(current))
        prefix = "  " * level
        lines.append(prefix + _node_line(current, max_value))
        listed = list(current.children or ())
        # Placed as _traverse places them: each node once, under its parent.
        children = [child for child in listed
                    if _placed_under(child, current, reachable)
                    and id(child) not in done]
        if len(listed) > len(children):
            lines.append(prefix + "  "
                         + _elsewhere_line(len(listed) - len(children)))
        index = 0
        while index < len(children):
            role = children[index].role
            end = index
            while end < len(children) and children[end].role == role:
                end += 1
            group = children[index:end]
            index = end
            if len(group) < run:
                for child in group:
                    emit(child, level + 1)
                continue
            for child in group[:keep]:
                emit(child, level + 1)
            rest = group[keep:]
            count = sum(sum(1 for _ in child.walk()) for child in rest)
            hidden += count
            inner = f" ({count} nodes with what is inside them)" if count != len(rest) else ""
            lines.append(f"{prefix}  … {len(rest)} more {role or '?'}{inner}")

    emit(node, 0)
    return "\n".join(lines), hidden


# -- matching ---------------------------------------------------------------

def match_pattern(value: str | None, pattern: str) -> bool:
    """Case-insensitive fnmatch with "|" alternation, against a maybe-None."""
    if value is None:
        return False
    value = str(value).lower()
    return any(fnmatch.fnmatch(value, p.strip().lower()) for p in pattern.split("|"))


def match_role(role: str | None, pattern: str) -> bool:
    """Role matching, with macOS's "AX" prefix optional.

    So `role="Button"` finds an AXButton on macOS and a Button on Windows,
    while `role="AXButton"` still means what it says.  This is as far as role
    unification honestly goes - a macOS AXTextField really is a Windows Edit,
    and no amount of aliasing makes those two names one vocabulary.
    """
    if role is None:
        return False
    if match_pattern(role, pattern):
        return True
    stripped = role[2:] if role.startswith("AX") else role
    return match_pattern(stripped, pattern)


def _first_name(*candidates) -> tuple[str | None, str | None]:
    """The first non-empty name among ``(source, text)`` pairs, with the source
    that answered.  ``(None, None)`` when an element offers no name at all -
    which is a fact worth carrying, not a blank to paper over: such an element
    cannot be addressed by name, only by role and position.
    """
    for source, text in candidates:
        if text:
            return str(text), source
    return None, None


def read_attributes(element, names):
    """The named attributes of one element, in as few round trips as the
    platform allows.

    An element that can answer them together does; anything else - a fake in
    a test, an element from a platform layer written before this existed - is
    asked one at a time and gives back the same dict.
    """
    batched = getattr(element, "get_attribute_values", None)
    if batched is not None:
        try:
            return batched(list(names))
        except Exception:
            return {}
    got = {}
    for name in names:
        try:
            got[name] = element.get_attribute_value(name)
        except Exception:
            got[name] = None
    return got
