"""The tools the agent gets, and why these ones.

They follow the escalation ladder in doc/dev/ai-integration.md §8.1: read the
screen that is already on it, ask the operator to open the state that is not,
and only then anything more expensive. `describe_screen` is rung 1 and the tool
everything else depends on - an action written without looking at the tree is
written against a remembered screen.

`start_action`/`get_action_result` are the other load-bearing pair (§8.3) -
two calls rather than one because an action runs for minutes and this
transport answers in one message. Without them the human is the transport for
every error message: they run the action, copy the traceback, paste it back.
With them the generate-verify loop closes, and loop iteration rate is what the
whole authoring approach lives or dies on.

`write_extension` is the only tool that writes, and it is fenced rather than
free: inside `extensions/` only, and over a module-shaped name only. It exists
because the operator was otherwise the transport for every iteration of every
fix - and because the manual step it replaces was never the review it
resembled; nobody reads what they paste.

`delete_extension` is that same fence, run in reverse, and it is a **rename**
rather than an unlink: a module leaves `extensions/` as a timestamped `.bak-`
beside itself. So the one tool here that sounds destructive destroys nothing,
and the directory a fix loop leaves cluttered can be tidied without the operator
being the transport for that either. Its one exception is asked for by name:
`keep_backup=False` moves the module and its backups to the OS Trash instead,
which leaves `extensions/` clean and is still undone by Put Back.

`keyhac/mcp/extensions.py` is the other half of that: an action class in
`extensions/` is runnable by `module.Class` without any `config.py` edit, and
those classes are the whole of the action surface. There is no registry of named
actions to consult first - `register_action` existed to add a `config.py` line
that nothing needs any more.

**Nothing here checks a permission**, and that is deliberate rather than
missing. The endpoint being reachable *is* the permission: it listens only
while the operator's switch is on, and that switch closes itself an hour after
they tick it (`Keymap._start_mcp_server`). Splitting it into a second, finer
switch was tried and undone - it left reading every open window as the
long-lived half and writing as the short-lived one, which is backwards, since
`describe_screen` is by far the larger exposure. So the statement of what a
running endpoint grants is short and whole: while it is open, code the operator
has not read can be written, run and taken back out again, and every window they
have open can be read. Nothing types text or presses a key.

THREADS. These run on the MCP server's threads, and that is fine for
everything they touch: elements and windows are read on the calling thread,
since Keyhac's own windows are not visible to them (issue #173). The
`ui.on_main_thread` wrappers that remain are harmless - they predate that -
and keep the reads of `keymap.focus` beside the key dispatch that writes it.
"""

from __future__ import annotations

import difflib
import keyword
import logging
import os
import re
import sys
import threading
import time

import keyhac
from desktop_io import capture, uitree
from keyhac.core import log, permissions
from desktop_io.focus import FOCUS_PATH_TRANS_TABLE
from keyhac.mcp import extensions
from keyhac.mcp.server import MAX_TOOL_WAIT, REQUEST_TIMEOUT

logger = log.getLogger("MCP")

#: Node budget for a screen dump.  Smaller than the library default: this text
#: goes into a model's context, and a 1000-node tree is mostly furniture.
#: Measured against real windows, 400 nodes of Finder costs ~1,700 tokens - a
#: whole window for the price of a short file, which is the budget this is set
#: to keep.
DEFAULT_MAX_NODES = 400

#: Ceiling on the replies that grow with what is on screen, in characters
#: (issue #67) - a `describe_screen` dump and a `read_text` buffer.
#:
#: For describe_screen, the node budget bounds how much is *read*, not how much is *returned*: a
#: line's length is the node's name, which is not truncated (web content puts
#: whole paragraphs there), plus two spaces of indent per level, 60 of them at
#: depth 30. And max_nodes is the caller's to raise - #67 was max_nodes=6000.
#:
#: The real ceiling is the MCP client's, and the protocol has no way to learn
#: it, so this sits under the smallest one known. Claude Code's tool-output
#: default is 25,000 tokens; Claude Desktop publishes none, and answers an
#: over-size reply with a generic error that loses the turn - which is what
#: #67 hit. Sized for the worst ratio rather than the usual one: English tree
#: text runs ~3-4 characters per token, but CJK names approach one token per
#: character, so 20,000 characters stays at or under ~20,000 tokens - 80% of
#: that default - whatever the screen's language. The same figure as
#: MAX_CAPTURE, the other reply that grows with what is on screen.
#:
#: For describe_screen a backstop, not the working budget: DEFAULT_MAX_NODES
#: keeps an ordinary read far below it (400 Finder nodes ~1,700 tokens).
#: read_text has no other bound at all - a terminal's scrollback is as long
#: as the session that produced it.
MAX_REPLY_CHARS = 20_000

#: What the content of a cut reply may use: the ceiling above, less room for
#: the note that says where the cut is - so the whole reply, note included,
#: stays under MAX_REPLY_CHARS. The longest note is describe_screen's, ~430
#: characters.
MAX_CUT_BODY = MAX_REPLY_CHARS - 500

#: The selector keys `describe_screen(within=)` takes - find_elements' own,
#: so a container is named the way any element is (issue #95).
WITHIN_KEYS = ("role", "name", "value", "identifier", "text")

#: A window with fewer elements than this has nothing in it at all.
EMPTY_WINDOW = 5

#: Ceiling on what `read_extension` returns, in bytes.  Generous: the
#: largest action written so far is about 15 KB, so this is four times the real
#: range and trips only on something that is not a hand-written action.
MAX_SOURCE = 64 * 1024


def _import_warnings_of(path: str) -> list[str]:
    """`extensions.import_warnings` for a file; nothing for one that cannot be read."""
    try:
        with open(path, encoding="utf-8") as stream:
            return extensions.import_warnings(stream.read())
    except (OSError, ValueError):
        return []


def _listdir(directory: str) -> list[str]:
    try:
        return os.listdir(directory)
    except OSError:
        return []


def _truncation_shape(nodes: list, max_depth: int, max_nodes: int) -> str:
    """The shape of what a bounded walk cut off, so the next call can be
    sized instead of guessed (issue #54).

    Which bound did the cutting is readable off each cut point: a node
    truncated at `max_depth` was cut by the depth bound, anywhere shallower
    by the node budget.  The walker already knew all of these numbers; this
    just stops discarding them.
    """
    cut = [node for node in nodes if node.truncated]
    capped = [node for node in cut
              if getattr(node, "_children_capped", None)]
    by_depth = sum(1 for node in cut if node.depth >= max_depth
                   and not getattr(node, "_children_capped", None))
    by_budget = len(cut) - by_depth - len(capped)
    bounds = []
    if by_depth:
        bounds.append(f"{by_depth} by max_depth={max_depth}")
    if by_budget:
        bounds.append(f"{by_budget} by the max_nodes={max_nodes} budget")
    if capped:
        # The bound no argument raises (PR #167): said with what does work.
        bounds.append(
            f"{len(capped)} by the platform listing only the first "
            f"{capped[0]._children_capped} children of an element - no "
            f"argument raises that one, so search for the element by "
            f"name or identifier, or within= a narrower container")
    return (f"reported {len(nodes)} node(s), cut off at {len(cut)} point(s) "
            f"({', '.join(bounds)}); deepest level reached: "
            f"{max(node.depth for node in nodes)}")


def _truncated_note(nodes: list, max_depth: int, max_nodes: int) -> str:
    """What a reply from a read its bounds cut short says about that."""
    return (f"[truncated: {_truncation_shape(nodes, max_depth, max_nodes)}. "
            + ("Raise the bound that did the cutting, or narrow with roles=, "
               if _raisable(nodes) else "")
            + "before concluding this is the whole screen]")


def _collapsed_note(hidden: int, total: int) -> str:
    """What a reply shortened by `uitree.collapsed_tree` says about itself."""
    return (f"\n\n[collapsed: this read was too large to return whole, so each long "
            f"run of same-role siblings shows its first two and a count. {hidden} of "
            f"{total} node(s) are not shown. To see some: within= the run's parent, "
            f"roles=, or find_elements for a specific one]")


def _cut_screen(text: str, total: int, scoped: bool, collapsed: bool = False) -> str:
    """A `describe_screen` reply cut to MAX_REPLY_CHARS, saying where - the
    body to MAX_CUT_BODY, so the note fits under the ceiling as well.

    Whole lines only, so every node shown is shown intact and can be copied
    into a selector. What is missing is everything after the cut in tree
    order - whole panels, not just the bottom of one - which is why the
    advice is to narrow rather than to page through it.
    """
    kept, size = [], 0
    for line in text.splitlines():
        if size + len(line) + 1 > MAX_CUT_BODY:
            break
        kept.append(line)
        size += len(line) + 1
    counted = [line for line in kept if not line.lstrip().startswith("… ")]
    shown = max(0, len(counted) - (1 if scoped else 0))
    return ("\n".join(kept)
            + f"\n\n[cut at {MAX_REPLY_CHARS} characters: showing {shown} of "
              f"{total} node(s), in tree order"
              + (", long same-role runs collapsed" if collapsed else "")
              + f" - everything after this line "
              f"is missing, not just the bottom of the window. A larger read "
              f"would be too large for the client to accept, so narrow it: "
              f"within= one container from the lines above, roles= for the "
              f"kinds of element you need, or find_elements for a specific "
              f"one]")


def _line_start(text: str, offset: int, limit: int) -> int:
    """The first line start at or after `offset`, if one comes before
    `limit`; otherwise `offset` itself (a range inside one long line)."""
    if offset == 0 or text[offset - 1] == "\n":
        return offset
    newline = text.find("\n", offset, limit)
    return newline + 1 if newline != -1 and newline + 1 < limit else offset


def _text_range(text: str, start: int | None) -> str:
    """At most MAX_REPLY_CHARS of `text`, and which characters they are.

    The end when no `start` is given, because that is where a scrollback's
    or a log's newest lines are - the reason it is usually being read. Cut
    on line boundaries where the range has any, so a regex written against
    the reply sees whole lines; the range reported is the one returned, so
    the next `start` follows on exactly. The `start` offered for going back
    is on a line boundary too, which costs an overlap of under one line with
    the range already read - a gap would be the alternative.
    """
    total = len(text)
    if start is None:
        begin = _line_start(text, max(0, total - MAX_CUT_BODY), total)
        end = total
    else:
        begin = min(max(0, start), total)
        end = min(total, begin + MAX_CUT_BODY)
        if end < total:
            newline = text.rfind("\n", begin, end)
            if newline > begin:
                end = newline + 1
    where = ("the end" if start is None and begin > 0 else
             "all of it" if begin == 0 and end == total else
             "a range")
    advice = []
    if begin > 0:
        before = _line_start(text, max(0, begin - MAX_CUT_BODY), begin)
        advice.append(f"start={before} reads what comes before")
    if end < total:
        advice.append(f"start={end} reads on")
    note = (f"[characters {begin}-{end} of {total} ({where}); "
            f"{' and '.join(advice) or 'nothing is left out'}. An action's "
            f"own read_text() gets the whole text - the cut is only this "
            f"reply's]")
    return f"{note}\n{text[begin:end]}"


def _raisable(nodes: list) -> bool:
    """Whether a max_* bound did any of the cutting - the only cuts that
    "raise the bound" advice can fix (PR #167: a walk cut only by the
    platform's sibling cap was told to raise one in the same breath as
    being told none would help)."""
    return any(node.truncated and not getattr(node, "_children_capped", None)
               for node in nodes)


def _portable_role_spelling(pattern: str) -> str | None:
    """The unprefixed spelling of an "AX"-prefixed role pattern, or None.

    "AX" is macOS vocabulary: an AX-prefixed pattern matches only macOS
    roles, while the unprefixed spelling matches the AX name there too, so
    it is the portable one (issue #69).  Purely syntactic - this reads the
    pattern, never the tree, so the no-match path stays a single walk
    (issue #76).  A wildcard-led remainder ("AX*") is left alone: stripping
    it would turn "every AX-prefixed role" into "everything".
    """
    branches = [b.strip() for b in pattern.split("|")]
    stripped = [b[2:] if (b[:2].lower() == "ax" and len(b) > 2
                          and b[2] not in "*?[") else b
                for b in branches]
    if stripped == branches:
        return None
    return "|".join(stripped)


#: Ceiling on a name used as a path qualifier - one line per match has to
#: stay readable, and the qualifier exists to split twins, not to quote them.
PATH_NAME_CHARS = 30


def _path_segment(node) -> str:
    """One ancestor as role(qualifier) - at most one qualifier.

    The identifier when there is one, else the name, else the bare role:
    the path exists to tell two same-role containers apart (issue #55),
    not to re-dump the tree, so one discriminating fact per level is the
    budget.
    """
    role = node.role or "?"
    if node.identifier:
        return f"{role}(#{node.identifier})"
    if node.name:
        name = str(node.name)
        if len(name) > PATH_NAME_CHARS:
            name = name[:PATH_NAME_CHARS] + "…"
        return f"{role}({name})"
    return role


def _parents(tree) -> dict:
    """Each node of a walked tree, by id, to the node it is shown under.

    The placement walk() and the dumps use, so an ancestor path names the
    same chain the reported tree shows - not UINode.parent, which can step
    through nodes no walk downwards reaches (Electron's root scroll area)
    and, under roles=, through nodes the filter did not report.
    """
    return {id(node): under
            for node, _level, under, _elsewhere in uitree._traverse(tree)
            if under is not None}


def _ancestor_path(node, parents: dict) -> str:
    """A match's ancestors, root-first, slash-joined; "" on the root itself.

    Read off the same walk that found the match, so it describes the
    searched snapshot, not a second one.  Where the DAG dedupe applies, a
    shared node's chain is the side the walk reached first, which is the
    honest description of the reported tree.
    """
    segments = []
    current = parents.get(id(node))
    while current is not None:
        segments.append(_path_segment(current))
        current = parents.get(id(current))
    return "/".join(reversed(segments))


#: Identifier shapes a framework generates rather than a person names: React's
#: useId (":r1:", "«r1»"), AppKit's "_NS:123", Ember's "ember123", Chromium
#: Views' "view_7" (a runtime counter, on every control in the title bar and
#: toolbar of Chrome, Edge and Electron applications on Windows), anything
#: carrying a long run of digits, hex/UUID runs, and ids with no letters at
#: all. They are unique today and renumbered on the next render, so offering
#: one as the narrowing would be advice that breaks the action later. A
#: heuristic, and deliberately one-sided: a real name it rejects only costs
#: the suggestion falling through to name or scope.
_GENERATED_ID = re.compile(
    r"^(:r\w*:|«r\w*»|_NS:\d+|ember\d+|view_\d+|.*\d{4,}.*|[0-9a-f-]{8,}"
    r"|[\W\d_]+)$",
    re.IGNORECASE)

#: Longest name offered verbatim as a narrowing; past it, a prefix pattern.
NARROWING_NAME_CHARS = 60


def _literal(text) -> str | None:
    """`text` as a pattern matching only itself, or None if it cannot be one.

    fnmatch metacharacters are bracketed; "|" is the alternation separator
    and has no escape, and the matcher strips each branch, so text carrying
    either cannot be written as an exact pattern.
    """
    text = str(text)
    if not text or "|" in text or text != text.strip():
        return None
    return re.sub(r"([*?\[])", r"[\1]", text)


def _name_patterns(name) -> list[str]:
    """Patterns for `name`, shortest first: a long name's prefix, then the
    whole name - which is longer to read but still separates two names that
    differ only past the prefix."""
    name = str(name)
    patterns = []
    if len(name) > NARROWING_NAME_CHARS:
        prefix = _literal(name[:NARROWING_NAME_CHARS].rstrip())
        if prefix:
            patterns.append(prefix + "*")
    whole = _literal(name)
    if whole:
        patterns.append(whole)
    return patterns


def _portable_role(role: str) -> str:
    return role[2:] if role.startswith("AX") and len(role) > 2 else role


def _selects(node, selector: dict) -> bool:
    """Whether `node` matches `selector`, the way find_elements matches."""
    for field_name, pattern in selector.items():
        value = getattr(node, field_name)
        if field_name == "role":
            if not uitree.match_role(value, pattern):
                return False
        elif not uitree.match_pattern(value, pattern):
            return False
    return True


def _container_selectors(node) -> list[dict]:
    """Role plus the one fact that best names a container, as selectors to
    try in order."""
    if not node.role:
        return []
    role = {"role": _portable_role(node.role)}
    if node.identifier and not _GENERATED_ID.match(str(node.identifier)):
        pattern = _literal(node.identifier)
        if pattern:
            return [{**role, "identifier": pattern}]
    if node.name:
        patterns = _name_patterns(node.name)
        if patterns:
            return [{**role, "name": pattern} for pattern in patterns]
    return [role]


def _keywords(selector: dict) -> str:
    return ", ".join(f"{key}={value!r}" for key, value in selector.items())


class _Uniqueness:
    """Whether each match of a search is the only one, and if not, what
    would make it so (issue #93).

    Computed from the snapshot the search walked, so the verdict is a
    measurement of the tree that was actually read rather than guidance
    about which selectors tend to be stable (the lesson of #58). Adding a
    criterion can only shrink a match set, so a narrowing is checked against
    the other matches alone; a container is checked twice, since a scoped
    search is two finds and the first one has to be unique as well.
    """

    def __init__(self, tree, matches: list, parents: dict):
        self.matches = matches
        self.match_ids = {id(match) for match in matches}
        self.parents = parents
        self.nodes = list(tree.walk())
        self.cut = any(node.truncated for node in self.nodes)
        self._selected: dict = {}

    def _only(self, selector: dict):
        """The one node in the walk `selector` matches, or None."""
        key = tuple(sorted(selector.items()))
        if key not in self._selected:
            hits = [n for n in self.nodes if _selects(n, selector)]
            self._selected[key] = hits[0] if len(hits) == 1 else None
        return self._selected[key]

    def narrowing(self, match) -> str:
        others = [m for m in self.matches if m is not match]

        def separates(field_name, pattern):
            return pattern is not None and not any(
                uitree.match_pattern(getattr(other, field_name), pattern)
                for other in others)

        identifier = match.identifier
        if identifier and not _GENERATED_ID.match(str(identifier)):
            pattern = _literal(identifier)
            if separates("identifier", pattern):
                return f"unique with identifier={pattern!r}"
        names = _name_patterns(match.name) if match.name else []
        for pattern in names:
            if separates("name", pattern):
                return f"unique with name={pattern!r}"
        # Nearest container first: the smallest scope is the one least
        # likely to move. The walk's root is skipped - it is the window the
        # search already ran in. Within a container the match's own name may
        # still be needed, when a sibling in the same container matches too.
        parents = self.parents
        ancestor = parents.get(id(match))
        while ancestor is not None and parents.get(id(ancestor)) is not None:
            for selector in _container_selectors(ancestor):
                if self._only(selector) is not ancestor:
                    continue
                inside = [node for node in ancestor.walk()
                          if id(node) in self.match_ids]
                if len(inside) == 1:
                    return f"unique within {_keywords(selector)}"
                for name in names:
                    if sum(uitree.match_pattern(node.name, name)
                           for node in inside) == 1:
                        return (f"unique within {_keywords(selector)}, "
                                f"with name={name!r}")
                break
            ancestor = parents.get(id(ancestor))
        return ("nothing separates it but its position - no identifier, "
                "name or container is its alone")


def _running_action(name: str):
    """A running action filed under `name`, whoever started it.

    `ThreadedAction._running` is the set Esc reaches, so it holds key-started
    actions the loader has never seen. Matched on the same name the run record
    was filed under, which is what makes the two ways of starting an action
    answer to one name at all.
    """
    from desktop_io.action import ThreadedAction

    with ThreadedAction._running_lock:
        running = tuple(ThreadedAction._running)
    for action in running:
        if getattr(action, "_run_record", None) is not None \
                and action._run_record.name == name:
            return action
    return None


#: MCP tool annotations (issue #94). The read/write split was already the
#: shape of the tool list - it is why write_config and write_extension are
#: separate tools - but it lived only in prose, where a client has to parse
#: descriptions to act on it. On the protocol, a client can approve reads and
#: gate writes by itself.
#:
#: openWorldHint defaults to true in the spec, so it is said explicitly: these
#: tools touch this desktop and ~/.keyhac, a closed set. start_action is the
#: exception - an action is arbitrary code, and may reach anything.
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}


def _writes(*, destructive: bool, idempotent: bool,
            open_world: bool = False) -> dict:
    return {"readOnlyHint": False, "destructiveHint": destructive,
            "idempotentHint": idempotent, "openWorldHint": open_world}


def _check_arguments(tool, arguments: dict) -> None:
    """Refuse arguments the schema does not name, saying what it does name.

    Issue #151: a wrong name used to arrive as Python's own "unexpected
    keyword argument" TypeError - and for the tools that take **criteria,
    not even that, but a failure from deep inside the search. The schema is
    the contract the client was shown, so it is what the call is checked
    against, and the refusal lists it.
    """
    properties = tool.schema.get("properties", {})
    required = tool.schema.get("required", [])
    unknown = sorted(set(arguments) - set(properties))
    missing = [key for key in required if arguments.get(key) is None]
    if not unknown and not missing:
        return
    takes = ", ".join(f"{key} (required)" if key in required else key
                      for key in properties) or "no arguments"
    problems = []
    if unknown:
        problems.append(f"does not take {', '.join(unknown)}")
    if missing:
        problems.append(f"needs {', '.join(missing)}")
    message = f"{tool.name} {' and '.join(problems)}. It takes: {takes}."
    if "predicate" in unknown:
        # The action API's escape hatch, and the one criterion a JSON call
        # cannot carry: it is a Python callable. Said specifically, because
        # the docs present it beside the others.
        message += (" predicate is action-only - a Python callable, which "
                    "cannot cross this connection. Search with the other "
                    "criteria here, and put the predicate in the action.")
    raise TypeError(message)


class Tool:
    """One callable, its JSON Schema, and the description the agent reads."""

    def __init__(self, name, description, schema, run, annotations):
        self.name = name
        self.description = description
        self.schema = schema
        self.run = run
        self.annotations = annotations

    def describe(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": self.schema, "annotations": self.annotations}


class ToolRegistry:
    """The tool set, bound to one Keymap."""

    def __init__(self, keymap):
        self.keymap = keymap
        self._loader = extensions.Loader()
        # start_action's "already running?" and the record that makes it so
        # are one step: the endpoint answers each connection on a thread of
        # its own, and two starts of one action arriving together must not
        # both get past the check.
        self._start_lock = threading.Lock()
        self.tools = {t.name: t for t in self._build()}

    def describe(self) -> list[dict]:
        return [tool.describe() for tool in self.tools.values()]

    def call(self, name: str, arguments: dict) -> str:
        tool = self.tools.get(name)
        if tool is None:
            raise KeyError(f"unknown tool {name!r} "
                           f"(have: {', '.join(sorted(self.tools))})")
        _check_arguments(tool, arguments)
        return tool.run(**arguments)

    # -- the tools -----------------------------------------------------------

    def _build(self) -> list[Tool]:
        string = {"type": "string"}
        integer = {"type": "integer"}
        window_args = {
            "app": {**string, "description": "Application name pattern "
                    "(fnmatch, '|' alternation, case-insensitive). Omitted "
                    "means the focused application."},
            "title": {**string, "description": "Window title pattern."},
        }
        return [
            Tool("list_windows",
                 "List the open windows: application, title, and whether each "
                 "is the focused one. Start here when you do not know what to "
                 "address.",
                 {"type": "object", "properties": {}},
                 self.list_windows,
                 READ_ONLY),
            Tool("get_focus",
                 "What currently has keyboard focus: application, window "
                 "title, and the focus path. Cheap, and usually tells you "
                 "which window the operator means. Its last line is the "
                 "running Keyhac's version.",
                 {"type": "object", "properties": {}},
                 self.get_focus,
                 READ_ONLY),
            Tool("describe_screen",
                 "Read a window's element tree as indented text - roles, "
                 "names, identifiers and values. **Do this before writing any "
                 "action**: selectors written from memory address a screen "
                 "that may not exist. If the state you need is not on screen "
                 "(a modal, a later wizard step), ask the operator to open it "
                 "and call this again.",
                 {"type": "object", "properties": {
                     **window_args,
                     "max_depth": {**integer, "description": "How deep to "
                                   "walk (default 14)."},
                     "max_nodes": {**integer, "description":
                                   f"Node budget (default {DEFAULT_MAX_NODES}). "
                                   f"However many are read, a reply past "
                                   f"{MAX_REPLY_CHARS} characters has its long "
                                   f"runs of same-role siblings collapsed, and "
                                   f"is cut if that is not enough - past that, "
                                   f"narrow with within= or roles= rather than "
                                   f"raising this."},
                     "roles": {**string, "description": "Only report elements "
                               "whose role matches this pattern."},
                     "within": {"type": "object", "description":
                                "Read only the container this selects - a "
                                "dialog, a sheet, one panel - instead of the "
                                "whole window. The same keys as find_elements "
                                "(role, name, value, identifier, text, and "
                                "max_depth / max_nodes for finding it); it "
                                "must match exactly one element. max_depth "
                                "then counts from the container, so the "
                                "budget goes further, and two reads of it "
                                "differ only where it changed. A container's "
                                "role is the platform's: a web dialog is a "
                                "Window on Windows, so a role found on one "
                                "OS may need an alternative ('Dialog|Window') "
                                "on the other.",
                                "properties": {
                                    **{key: string for key in WITHIN_KEYS},
                                    "max_depth": integer,
                                    "max_nodes": integer},
                                "additionalProperties": False}}},
                 self.describe_screen,
                 READ_ONLY),
            Tool("find_elements",
                 "Search a window for elements matching role / name / value / "
                 "identifier / text, and report what each one is, with its "
                 "ancestor path - which is how to tell two same-role "
                 "containers apart. Use when a full tree is more than you "
                 "need, or to check that a selector you are about to write "
                 "actually matches. Says whether the match is unique; when "
                 "it is not, find() would take the first, so each match "
                 "comes with the identifier, name or container that would "
                 "make it the only one.",
                 {"type": "object", "properties": {
                     **window_args,
                     "role": {**string, "description": "Role pattern. The AX "
                              "prefix may be dropped in the pattern ('Row' "
                              "matches AXRow); an AX-prefixed pattern matches "
                              "only macOS roles."},
                     "name": {**string, "description": "Label pattern."},
                     "value": {**string, "description": "Content pattern."},
                     "identifier": {**string, "description":
                                    "DOM id / AutomationId pattern."},
                     "text": {**string, "description":
                              "Matches label and content together."},
                     "limit": {**integer, "description": "Maximum matches "
                               "to report (default 20)."},
                     "offset": {**integer, "description": "Matches to skip "
                                "before reporting - for reading past the "
                                "first `limit` of a long list (default 0)."},
                     "max_depth": {**integer, "description": "How deep to "
                                   f"search (default {uitree.DEFAULT_MAX_DEPTH}"
                                   "). Web content can nest controls 30+ "
                                   "levels down; a search this bound cut "
                                   "short says so, and which bound to "
                                   "raise."},
                     "max_nodes": {**integer, "description": "Node budget for "
                                   "the search (default "
                                   f"{uitree.DEFAULT_MAX_NODES})."}}},
                 self.find_elements,
                 READ_ONLY),
            Tool("read_text",
                 "Read an element's whole text content - a terminal's "
                 "scrollback, an editor buffer, a log block. The control tree "
                 "does not reach into text, so this is the only way to get at "
                 "it; extract what you need from the result with a regex.",
                 {"type": "object", "properties": {
                     **window_args,
                     "identifier": {**string, "description":
                                    "Identifier of the element to read."},
                     "role": {**string, "description": "Role of the element "
                              "to read, if it has no identifier."},
                     "name": {**string, "description": "Label of the element "
                              "to read."},
                     "start": {**integer, "description": "Character offset "
                               "to read from. Omitted, a text longer than "
                               f"{MAX_REPLY_CHARS} characters returns its "
                               "end - the newest part of a scrollback or log; "
                               "pass an offset to read another part. The "
                               "reply says which range it holds."}}},
                 self.read_text,
                 READ_ONLY),
            Tool("enable_content_access",
                 "Ask a Chromium or Electron application (Chrome, Edge, VS "
                 "Code, Slack) to expose its content. On macOS they build no "
                 "accessibility tree until asked - a loaded page reads as "
                 "browser chrome with no document in it. Call this when "
                 "describe_screen shows a browser with no page in it. Windows "
                 "needs nothing equivalent and reports that it did nothing.",
                 {"type": "object", "properties": {
                     **window_args,
                     "enable": {"type": "boolean", "description":
                                "False to turn it back off when done."}}},
                 self.enable_content_access,
                 _writes(destructive=False, idempotent=True)),
            Tool("list_actions",
                 "The action classes in ~/.keyhac/extensions/ - addressed as "
                 "module.Class - which are running now, and how the last run "
                 "of each ended. They need no config.py entry to be listed or "
                 "run; the operator's edit comes later, to put a working one "
                 "on a key. Found by reading the files, so listing never "
                 "executes them.",
                 {"type": "object", "properties": {}},
                 self.list_actions,
                 READ_ONLY),
            Tool("start_action",
                 "Start an action class and return immediately. **It is not "
                 "finished when this returns** - call get_action_result for "
                 "what it did. Actions here drive real applications and can "
                 "take minutes, which is why starting and collecting are "
                 "separate steps. Takes a module.Class from list_actions, and "
                 "re-imports the file when it has changed - so write_extension "
                 "then start_action needs no reload_config in between. "
                 "`arguments` go to the class's constructor for this run "
                 "only - a trial on one item (`{\"limit\": 1}`) runs the file "
                 "as delivered, and a later start without them gets its "
                 "defaults again.",
                 {"type": "object", "properties": {
                     "name": {**string, "description":
                              "module.Class, from list_actions."},
                     "arguments": {"type": "object", "description":
                                   "Keyword arguments for the constructor, "
                                   "as a JSON object. Omit to use its "
                                   "defaults - which is how a key or the Run "
                                   "page starts it."}},
                  "required": ["name"]},
                 self.start_action,
                 _writes(destructive=True, idempotent=False, open_world=True)),
            Tool("get_action_result",
                 "Wait for an action to finish and return everything it "
                 "logged or printed, with the traceback if it raised. Blocks "
                 "up to `wait` seconds; if it is still running when that is "
                 "up, that is the answer - call again. This is how you check "
                 "your own work: write it, start it, read what happened, fix "
                 "it, write it again.",
                 {"type": "object", "properties": {
                     "name": {**string, "description":
                              "module.Class, from list_actions."},
                     "wait": {**integer, "description":
                              f"Seconds to wait for it to finish (default 30, "
                              f"0 to look without waiting - which is how to "
                              f"poll a long action cheaply). Capped at "
                              f"{MAX_TOOL_WAIT:.0f}s however large you ask: "
                              f"past that the connection, not the action, is "
                              f"what answers. An action still running at the "
                              f"cap is reported as such, with what it has "
                              f"logged so far."},
                     "level": {**string, "description":
                               "Lowest log severity to return: DEBUG, INFO, "
                               "WARNING or ERROR (default INFO, which hides "
                               "the per-keystroke DEBUG stream; print() "
                               "output always comes through)."},
                     "tail": {**integer, "description":
                              "Only the last N lines of the output (default: "
                              "all of it)."}},
                  "required": ["name"]},
                 self.get_action_result,
                 READ_ONLY),
            Tool("cancel_action",
                 "Stop a running action - the same thing the operator's Esc "
                 "does. It unwinds rather than being killed, so progress it "
                 "has already recorded stays recorded.",
                 {"type": "object", "properties": {
                     "name": {**string, "description":
                              "module.Class, from list_actions."}},
                  "required": ["name"]},
                 self.cancel_action,
                 _writes(destructive=False, idempotent=True)),
            Tool("describe_keymap",
                 "The key tables this configuration defined: their conditions, "
                 "which ones match the current focus, and what each binds. "
                 "**This is how you check a key binding**, because nothing here "
                 "can press a key - it tells you the binding landed in the "
                 "table you meant and that the table applies where the operator "
                 "is; only whether pressing it feels right is left to them. It "
                 "also reports the live focus path, which is what a "
                 "focus_path_pattern is written against, and its first line "
                 "is the running Keyhac's version.",
                 {"type": "object", "properties": {}},
                 self.describe_keymap,
                 READ_ONLY),
            Tool("read_config",
                 "Read ~/.keyhac/config.py - the operator's own configuration: "
                 "key tables, bindings, and the lines that wire up actions. "
                 "Read it before proposing any change to it.",
                 {"type": "object", "properties": {}},
                 self.read_config,
                 READ_ONLY),
            Tool("write_config",
                 "Replace ~/.keyhac/config.py, keeping a backup. Separate from "
                 "write_extension because the stakes differ: a module in "
                 "extensions/ is inert until something names it, while this "
                 "file runs at every start and takes the operator's key "
                 "bindings down with it if it is wrong. **Read it first** - "
                 "this replaces the whole file, and it is theirs. It is also "
                 "the only thing you can do that outlives the endpoint's hour, "
                 "so say what you changed.",
                 {"type": "object", "properties": {
                     "source": {**string, "description": "The complete file."}},
                  "required": ["source"]},
                 self.write_config,
                 _writes(destructive=True, idempotent=True)),
            Tool("list_extensions",
                 "The files in ~/.keyhac/extensions/, with what each one "
                 "holds. list_actions shows what can be *run*; this shows what "
                 "is on disk, including helper modules that define no action "
                 "class and so never appear there.",
                 {"type": "object", "properties": {}},
                 self.list_extensions,
                 READ_ONLY),
            Tool("read_extension",
                 "Read a module in ~/.keyhac/extensions/ - the whole file, as "
                 "it is on disk right now. **Call this before changing an "
                 "action you did not write in this conversation**: "
                 "write_extension replaces the entire file, so editing one you "
                 "have not read means reconstructing it from a guess and "
                 "silently dropping whatever you did not know was in it. Also "
                 "reads helper modules the action imports, which list_actions "
                 "does not show.",
                 {"type": "object", "properties": {
                     "name": {**string, "description": "Module name, with no "
                              "path and no .py suffix: \"open_issues\"."}},
                  "required": ["name"]},
                 self.read_extension,
                 READ_ONLY),
            Tool("write_extension",
                 "Save an action module into ~/.keyhac/extensions/ - the whole "
                 "file, replacing whatever is there and keeping a backup. This "
                 "is how you close the loop yourself: write, start_action, "
                 "get_action_result, write again - no config.py edit and no "
                 "reload in between. It replaces rather than patches, so call "
                 "read_extension first if you did not write the current "
                 "contents.",
                 {"type": "object", "properties": {
                     "name": {**string, "description": "Module name, with no "
                              "path and no .py suffix: \"open_issues\"."},
                     "source": {**string, "description": "The complete file. "
                                "Partial content replaces the whole module, "
                                "so send all of it every time."}},
                  "required": ["name", "source"]},
                 self.write_extension,
                 _writes(destructive=True, idempotent=True)),
            Tool("delete_extension",
                 "Remove a module from ~/.keyhac/extensions/ - **renamed to a "
                 "timestamped .bak- beside it rather than unlinked**, so the "
                 "operator can put it back. For what an authoring session "
                 "leaves behind: a module written under the wrong name, a "
                 "helper that got folded back into the action. It does not "
                 "touch config.py - so if that file imports the module, the "
                 "reply says so, and taking those lines out is the next thing "
                 "to offer. For a throwaway of your own, keep_backup=false "
                 "moves it and every backup of it to the Trash instead, "
                 "leaving nothing in extensions/ - the operator can still put "
                 "it back. Where the Trash cannot take it, it is renamed as "
                 "usual and the reply says why.",
                 {"type": "object", "properties": {
                     "name": {**string, "description": "Module name, with no "
                              "path and no .py suffix: \"open_issues\"."},
                     "keep_backup": {"type": "boolean", "description":
                                     "False to move the module and every .bak- "
                                     "of it to the Trash rather than leave a "
                                     ".bak- beside it. Default true."}},
                  "required": ["name"]},
                 self.delete_extension,
                 _writes(destructive=True, idempotent=False)),
            Tool("reload_config",
                 "Reload ~/.keyhac/config.py and report whether it loaded: the "
                 "first line is `loaded`, or `FAILED to load` with the "
                 "traceback below it, and the previous key tables stay active "
                 "until it loads. Use it "
                 "**after the operator edits that file**, to check their paste "
                 "still loads and to hand back the error if it does not. "
                 "**Not part of the authoring loop**: an action class in "
                 "extensions/ is re-read whenever its file changes, so calling "
                 "this between rounds only rebuilds the operator's live key "
                 "bindings for nothing.",
                 {"type": "object", "properties": {}},
                 self.reload_config,
                 _writes(destructive=False, idempotent=True)),
        ]

    # -- implementations -----------------------------------------------------

    @property
    def ui(self):
        return self.keymap.ui

    def _window(self, app=None, title=None):
        """The window a tool should act on, or a clear error saying why not."""
        if app is None and title is None:
            node = self.ui.focused()
            if node is None:
                raise RuntimeError(
                    "nothing readable has keyboard focus - nothing at all, or "
                    "one of Keyhac's own windows, which these tools do not "
                    "read; pass app= or title=, or call list_windows")
            return node
        window = self.ui.window(app=app, title=title)
        if window is None:
            raise RuntimeError(
                f"no window matching app={app!r} title={title!r}; "
                f"call list_windows to see what is open")
        return window

    def list_windows(self) -> str:
        # On macOS Focus.window_title is captured off the focus-path walk and
        # arrives transliterated (FOCUS_PATH_TRANS_TABLE: "(" -> "<", ":" ->
        # "-", ...); enumerated window titles are raw.  Normalizing both sides
        # makes the comparison mean "same window" on both OSes - the table
        # maps onto characters it never maps from, so re-applying it to an
        # already-escaped title changes nothing.  Issue #73.
        def normalize(title):
            return title.translate(FOCUS_PATH_TRANS_TABLE) if title else title

        def read():
            focus = self.keymap.read_focus()
            focused = ((focus.app_name, normalize(focus.window_title))
                       if focus else (None, None))
            lines = []
            for window in self.keymap.list_windows():
                mark = ("*" if (window.app_name, normalize(window.title)) == focused
                        else " ")
                lines.append(f"{mark} {window.app_name or '?'}: "
                             f"{window.title or '(untitled)'}")
            return lines

        lines = self.ui.on_main_thread(read)
        if not lines:
            return "no windows"
        return "\n".join(["('*' marks the focused window)"] + lines)

    def get_focus(self) -> str:
        # read_focus rather than the snapshot: the snapshot is as old as the
        # last key event - empty after a reload (issue #196), the old window
        # after a focus change with no key pressed (issue #313) - and an
        # agent cannot press one.
        def read():
            focus = self.keymap.read_focus()
            if focus is None:
                return None
            return (f"application: {focus.app_name}\n"
                    f"window: {focus.window_title}\n"
                    f"path: {focus.path}")

        # The version closes it because this is the cheapest call either of
        # the skill's jobs makes, and the skill checks it here (issue #191).
        focused = self.ui.on_main_thread(read) or "nothing focused"
        return f"{focused}\nkeyhac: {keyhac.__version__}"

    def _container(self, window, within) -> tuple:
        """The one element `within` selects, and the line that places it.

        Exactly one, or an error the caller can act on: a scope that silently
        took the first of several would be the ambiguity find_elements now
        reports (issue #93), moved somewhere nobody looks.
        """
        if not isinstance(within, dict):
            raise ValueError("within= takes an object of find_elements keys, "
                             "such as {\"role\": \"Sheet\"}")
        unknown = set(within) - set(WITHIN_KEYS) - {"max_depth", "max_nodes"}
        if unknown:
            raise ValueError(f"within= does not take {sorted(unknown)}; it "
                             f"takes {', '.join(WITHIN_KEYS)}, max_depth and "
                             f"max_nodes")
        criteria = {k: within[k] for k in WITHIN_KEYS
                    if within.get(k) is not None}
        if not criteria:
            raise ValueError("within= needs at least one of "
                             + "/".join(WITHIN_KEYS))
        bounds = {k: int(within[k]) for k in ("max_depth", "max_nodes")
                  if within.get(k) is not None}
        # The walk and the match are split, as in find_elements, so the tree
        # the container was found in is still here to place it by its path.
        tree = window.reread(**bounds)
        matches = uitree._matching(tree, **criteria)
        parents = _parents(tree)
        if not matches:
            raise RuntimeError(
                f"no container matching within={criteria}. find_elements with "
                f"the same keys shows what is there; if the container sits "
                f"deep in web content, put a larger max_depth inside within=. "
                f"A role written on one OS may be named differently on the "
                f"other - a web dialog is a Window on Windows")
        if len(matches) > 1:
            listed = "\n".join(
                f"  {node!r} path={_ancestor_path(node, parents) or '(root)'}"
                for node in matches[:10])
            raise RuntimeError(
                f"within={criteria} matches {len(matches)} elements - it has to "
                f"select one. find_elements with the same keys says what would "
                f"single each out:\n{listed}")
        container = matches[0]
        path = _ancestor_path(container, parents)
        return container, (f"[within {container!r}"
                           + (f", path={path}" if path else "") + "]")

    def describe_screen(self, app=None, title=None, max_depth=14,
                        max_nodes=DEFAULT_MAX_NODES, roles=None,
                        within=None) -> str:
        max_depth, max_nodes = int(max_depth), int(max_nodes)
        window = self._window(app, title)
        placed = None
        if within is not None:
            window, placed = self._container(window, within)
        tree = window.reread(max_depth=max_depth, max_nodes=max_nodes,
                             roles=roles)
        nodes = list(tree.walk())
        text = tree.dump()
        if placed is not None:
            text = f"{placed}\n{text}"

        # Order matters, and the first two cases are the ones that would
        # otherwise send a model down a dead end. A Chromium or Electron window
        # with no document in it is a browser shell whose renderer has built no
        # accessibility tree, and the two reasons for that need opposite moves:
        # ask (enable_content_access), or wait (it was asked, and the document
        # is still coming). Issue #56: one hint covered both and named the
        # wrong one, which sent a session that had already enabled it looking
        # for a switch that was on.
        #
        # The discriminator is the absence of a web area, not how little hangs
        # off one. Measured 2026-09-13 on Chrome 153 and VS Code 24.18: a
        # Chromium application that has not been asked exposes no web area at
        # all (fresh Chrome on a loaded page, 37 nodes and zero web areas at
        # any depth; fresh Electron, 13), and so does one mid-navigation. A
        # *small* web area means the opposite - example.com reads fully in 8
        # nodes - and the old "fewer than 40 nodes under the web area" test
        # fired on exactly those: small pages, documents cut off by max_depth
        # (Claude's 537 nodes read as 20 at depth 14), and the 2-node hidden
        # web areas Electron applications carry beside the real one.
        #
        # Both are statements about a whole window, so a read scoped with
        # within= skips them: a small dialog is not an empty window, and a
        # native panel inside a browser has no business holding a document.
        missing_document = None
        if placed is None and not any((area.role or "").endswith("WebArea")
                                      for area in nodes):
            asked = self.ui._content_access_state(window)
            if asked is False:
                missing_document = (
                    "[no document in this window, and its application has not "
                    "been asked for one - this is what a Chromium or Electron "
                    "application (Chrome, Edge, VS Code, Slack, Claude) looks "
                    "like before enable_content_access. Call it, then read "
                    "again; the tree takes a moment to build (measured 2-3s). "
                    "Raising max_nodes will not help.]")
            elif asked is True:
                missing_document = (
                    "[no document in this window, but its application has "
                    "already been asked for one - so this is a document that "
                    "is not there yet, still loading or mid-navigation. Read "
                    "again in a moment (measured: under a second on a loaded "
                    "page, as long as the page takes to arrive otherwise). "
                    "Calling enable_content_access again changes nothing.]")
            elif any(str(node.identifier or "").startswith("BrowserView")
                     for node in nodes):
                # Safari (issue #178): no switch to ask, but the same empty
                # state - a BrowserView with no web area under it. Measured on
                # a fresh load: 24 nodes and no document 0.03 s after the
                # title appears, the document 0.15 s later; and a clean-room
                # read once met it long after loading, without a cause found.
                # Either way it read as a window with nothing in it, and said
                # nothing; the move that worked there was a search.
                missing_document = (
                    "[no document in this Safari window - its web view "
                    "(#BrowserView) has nothing under it yet. Safari builds "
                    "the page's tree a moment after the page appears, so read "
                    "again; if it is still empty, find the document with "
                    "find_elements(role=\"WebArea\") and read it with "
                    "within={\"role\": \"WebArea\"}. Raising max_nodes "
                    "will not help.]")

        if len(text) > MAX_REPLY_CHARS:
            # Shorter first, then cut: a run of table rows is what usually fills
            # a reply, and what follows it is what was being looked for. Only
            # here, because a selector may need a row that collapsing hides, so
            # a read that fits comes back whole (issue #67).
            short, hidden = uitree.collapsed_tree(tree)
            if placed is not None:
                short = f"{placed}\n{short}"
            if hidden:
                # The read's own bound still has to be said: what a truncated
                # read never reached is not in the count of what was collapsed.
                notes = _collapsed_note(hidden, len(nodes))
                if any(node.truncated for node in nodes):
                    notes += "\n\n" + _truncated_note(nodes, max_depth, max_nodes)
                if len(short) + len(notes) <= MAX_REPLY_CHARS:
                    return short + notes
            # Cut on a line boundary and said out loud, ahead of the bound
            # hints below: "raise max_nodes" is the opposite of the advice a
            # reply that is already too large needs.
            return _cut_screen(short if hidden else text, len(nodes), placed is not None,
                               collapsed=bool(hidden))
        if missing_document:
            text += f"\n\n{missing_document}"
        elif placed is None and len(nodes) < EMPTY_WINDOW:
            text += (f"\n\n[only {len(nodes)} element(s) - this window exposes "
                     f"essentially nothing. Check list_windows for a better "
                     f"target.]")
        elif any(node.truncated for node in nodes):
            # With the shape of the cut, not just the fact of one (issue #54):
            # "raise max_nodes" without saying from what left the next value a
            # guess, and a measured session guessed twice.
            text += "\n\n" + _truncated_note(nodes, max_depth, max_nodes)
        return text

    def find_elements(self, app=None, title=None, limit=20, offset=0,
                      max_depth=None, max_nodes=None, **criteria) -> str:
        criteria = {k: v for k, v in criteria.items() if v is not None}
        if not criteria:
            raise ValueError("give at least one of role/name/value/"
                             "identifier/text")
        window = self._window(app, title)
        max_depth = (uitree.DEFAULT_MAX_DEPTH if max_depth is None
                     else int(max_depth))
        max_nodes = (uitree.DEFAULT_MAX_NODES if max_nodes is None
                     else int(max_nodes))
        # One walk, searched here rather than through find_all (issue #151).
        # find_all hands back only the matches, so its walk's truncation
        # marks died inside it, and a no-match could not say whether the
        # bounds had cut the search short - the diagnostic that re-walked to
        # recover them was reverted (#76) for describing a second snapshot.
        # Walking with reread and matching privately keeps the one tree the
        # search actually saw, at the same cost, with no public stats class.
        tree = window.reread(max_depth=max_depth, max_nodes=max_nodes)
        matches = uitree._matching(tree, **criteria)
        if not matches:
            text = f"no element matching {criteria}"
            nodes = list(tree.walk())
            if any(node.truncated for node in nodes):
                text += (f"\n\n[the search was cut short, so this does not "
                         f"mean the element is absent - "
                         f"{_truncation_shape(nodes, max_depth, max_nodes)}"
                         + (". Raise the bound that did the cutting and "
                            "search again; web content can nest controls "
                            "30+ levels down]"
                            if _raisable(nodes) else "]"))
            role = criteria.get("role")
            suggested = (_portable_role_spelling(role)
                         if isinstance(role, str) else None)
            if suggested:
                text += (f'\n\n[an "AX"-prefixed role pattern only matches '
                         f'macOS roles - the unprefixed spelling matches the '
                         f'AX name too and is the portable one: try '
                         f'role="{suggested}"]')
            return text
        # A count is not neutral (issue #93): a selector matching more than
        # one element is a prediction that find() will grab whichever comes
        # first at run time. So the verdict comes first, and each ambiguous
        # match says what would single it out.
        parents = _parents(tree)
        uniqueness = _Uniqueness(tree, matches, parents)
        if len(matches) == 1:
            lines = ["1 match - unique: find() with these criteria gets this "
                     "element."]
        else:
            lines = [f"{len(matches)} matches - ambiguous: find() with these "
                     f"criteria gets only the first in tree order. Under each, "
                     f"what would make it the only match:"]
        # Paged rather than only cut (issue #151): "... and N more" with no
        # way to reach them left the tail of a long match list unreadable.
        first = max(0, int(offset))
        if first >= len(matches):
            return (f"{len(matches)} match(es) - offset={first} is past the "
                    f"last one; offsets run 0 to {len(matches) - 1}.")
        shown = matches[first:first + int(limit)]
        if first:
            lines.append(f"  (from match {first + 1})")
        for node in shown:
            line = f"  {node!r} value={node.value!r} rect={node.rect}"
            path = _ancestor_path(node, parents)
            if path:
                line += f" path={path}"
            lines.append(line)
            if len(matches) > 1:
                lines.append(f"    -> {uniqueness.narrowing(node)}")
        rest = len(matches) - first - len(shown)
        if rest > 0:
            lines.append(f"  ... and {rest} more - offset={first + len(shown)} "
                         f"shows the next")
        if uniqueness.cut:
            lines.append(
                "\n[the walk was cut off by its bounds, so this is unique / "
                "ambiguous within what was read: an element past the cut could "
                "also match. Raise max_depth / max_nodes to be sure]")
        return "\n".join(lines)

    def read_text(self, app=None, title=None, start=None, **criteria) -> str:
        criteria = {k: v for k, v in criteria.items() if v is not None}
        window = self._window(app, title)
        node = window.find(**criteria) if criteria else window
        if node is None:
            raise RuntimeError(f"no element matching {criteria}")
        text = node.read_text()
        if not text:
            return (f"{node!r} has no text content "
                    f"(its value is {node.value!r})")
        if start is None and len(text) <= MAX_REPLY_CHARS:
            return text
        return _text_range(text, None if start is None else int(start))

    def enable_content_access(self, app=None, title=None, enable=True) -> str:
        window = self._window(app, title)
        did = self.ui.enable_content_access(window, bool(enable))
        if not did:
            return ("this platform needs no accessibility switch "
                    "(Windows enables the renderer tree when a UIA client "
                    "attaches); call describe_screen again and retry if the "
                    "content is not there yet")
        return (f"content access {'enabled' if enable else 'disabled'}; "
                f"call describe_screen again to see the difference")

    def _state(self, name: str, running) -> str:
        run = capture.get_run(name)
        if name in running:
            return f"RUNNING for {run.seconds:.0f}s"
        if run is not None:
            return f"last run: {run.status}"
        return "not run yet"

    def list_actions(self) -> str:
        """What is in `extensions/`."""
        # Read out of the files, never imported, so this costs nothing and
        # executes nothing - see keyhac/mcp/extensions.py.
        found = extensions.discover(self.keymap.extensions_dir)
        if not found:
            return (f"no action classes in {self.keymap.extensions_dir}. "
                    f"write_extension puts one there; it needs to subclass "
                    f"ThreadedAction to be found.")
        running = capture.running_names()
        lines = ["action classes in extensions/:"]
        for action in found:
            lines.append(f"{action.describe()} - "
                         f"{self._state(action.name, running)}")
        return "\n".join(lines)

    def _action(self, name: str):
        """Resolve a name for *reading* - results, cancellation.

        Deliberately ungated and import-free: a run that started while the
        window was open must stay readable after it closes, or the model loses
        the traceback for the thing it just ran.

        Two places to look, because there are two ways to start one. The
        loader's cache holds what `start_action` made; a run the operator
        triggered with a key was made by their `config.py` and is reachable
        only while it is running, through the set the Esc key uses. Without the
        second, `cancel_action` could not stop an action the operator started -
        which is the half of issue #42 that survived naming the runs alike.
        """
        action = self._loader.cached(name)
        if action is None:
            action = _running_action(name)
        if action is None:
            raise KeyError(f"{name!r} has not been started; call list_actions")
        return action

    def _startable(self, name: str, arguments: dict | None = None):
        """Resolve a name for *running*.

        No permission check: the endpoint being reachable at all is the
        permission. It listens only while the operator's switch is on, and the
        switch closes itself - see `Keymap._start_mcp_server`.
        """
        if arguments is not None and not isinstance(arguments, dict):
            raise KeyError(f"arguments must be a JSON object of keyword "
                           f"arguments, not {type(arguments).__name__}")
        arguments = arguments or {}
        found = {action.name: action
                 for action in extensions.discover(self.keymap.extensions_dir)}
        action = found.get(name)
        if action is None:
            raise KeyError(f"no action class named {name!r}; call list_actions")
        missing = [arg for arg in action.required if arg not in arguments]
        if missing:
            raise KeyError(
                f"{name} takes constructor arguments with no default "
                f"({', '.join(missing)}), so it cannot be started without "
                f"them. Give them defaults - a key or the Run page starts it "
                f"with none - or pass them in `arguments` for this run.")
        # Re-imports when the file has moved, so write_extension followed by
        # start_action runs what was just written, with no reload_config
        # between them.
        return self._loader.instantiate(action, arguments)

    def start_action(self, name: str, arguments: dict | None = None) -> str:
        """Start it and get out of the way.

        Asynchronous by design rather than because the transport forced it.
        The endpoint answers one JSON message per request with no stream to
        push progress over, and §2's actions run for minutes - so a call that
        waited for the end would be a call that times out for exactly the
        class of work this exists to serve. Two shapes of reply depending on
        how fast the action happened to be would be worse still: the branch
        would hinge on the least predictable thing there is.
        """
        with self._start_lock:
            return self._start_action(name, arguments)

    def _start_action(self, name: str, arguments: dict | None) -> str:
        # Before resolving, not after: a start with other arguments makes a new
        # instance and replaces the cached one, which is the one cancel_action
        # reaches - so resolving first would take a running action out of reach
        # of its stop button.
        previous = capture.get_run(name)
        if previous is not None and previous.running:
            return (f"{name} is already running - get_action_result to watch "
                    f"it, or cancel_action to stop it.")
        action = self._startable(name, arguments)

        # Opened here, on the calling thread, and handed to the worker - not
        # opened inside it. This call returns immediately by design, and a
        # get_action_result arriving before the worker reached `cancellable`
        # used to find the *previous* run of this name still on file: finished,
        # so wait_for_run answered at once and the model read the last run's
        # output as this one's. Which is the one failure the pair exists to
        # prevent. It also makes the already-running guard above true for a
        # second start_action inside that same window.
        # The stop button with it, for the same window: cancel_action reads
        # the flag off the instance, and one made by the worker would not be
        # there yet - or would replace one already set.
        action._cancel_flag = threading.Event()
        run = capture.start_run(name)

        # Always a ThreadedAction: that is what the scan matches on, and what
        # instantiate() confirms. So `cancellable` files the traceback and
        # closes the record - the same path a key press takes, which is what
        # makes a run started from here and one started by a key report
        # identically.
        def body():
            try:
                with action.cancellable(name, run=run):
                    self.ui.on_main_thread(action.starting)
                    result = action.run()
                    self.ui.on_main_thread(lambda: action.finished(result))
            except BaseException:                         # noqa: BLE001
                # Recorded by cancellable() on the way out; re-raising here
                # would only reach a daemon thread nobody is watching.
                pass

        try:
            threading.Thread(target=body, name=f"mcp-{name}",
                             daemon=True).start()
        except BaseException as error:                    # noqa: BLE001
            # A record left open would answer "still running" forever and the
            # guard above would refuse every later start of this action.
            run.finish("failed", f"the action's thread did not start: {error}")
            raise
        return (f"{name} started. Call get_action_result to see what it did.")

    def get_action_result(self, name: str, wait: int = 30,
                          level: str = "INFO", tail=None) -> str:
        # Never longer than the client will wait (issue #70). An action that
        # legitimately blocks for minutes - a `code --wait`, a form behind a
        # slow network - is exactly when a caller reaches for wait=120, and
        # that is the ask that cannot be answered: the transport gives up
        # first, and its timeout carries nothing about the run. Waiting less
        # than asked costs one more round trip; waiting longer costs the
        # answer.
        asked = float(wait)
        waited = min(asked, MAX_TOOL_WAIT)
        # No name resolution first: the run record is the whole answer, and a
        # class that has been listed but never started should read as "not run"
        # rather than as an unknown name. It also keeps a result readable after
        # the authoring window has closed under a run that already happened.
        run = capture.wait_for_run(name, waited)
        if run is None:
            return (f"{name} has not been run since Keyhac started. "
                    f"start_action runs it.")
        # INFO by default (issue #71): an action typing its way through a form
        # leaves thousands of keymap DEBUG lines around the two INFO lines
        # that carry the result, and the model reading this pays for all of
        # them. The cut announces itself, so the DEBUG stream is one call away.
        text = run.report(level=level,
                          tail=int(tail) if tail is not None else None)
        if run.running and waited < asked:
            # Said out loud, because otherwise the cut is invisible: a caller
            # that asked for 120s and was answered in 45 would read the run as
            # having been watched twice as long as it was.
            text += (f"\n\n[waited {waited:.0f}s, not the {asked:.0f}s asked "
                     f"for: a call that blocks past {REQUEST_TIMEOUT:.0f}s is "
                     f"answered by the client's own timeout instead, which "
                     f"says nothing about the run. Ask again - nothing was "
                     f"lost, and the log resumes where this one ends.]")
        return text

    def cancel_action(self, name: str) -> str:
        action = self._action(name)
        run = capture.get_run(name)
        if run is None or not run.running:
            return f"{name} is not running."
        flag = getattr(action, "_cancel_flag", None)
        if flag is None:
            return (f"{name} is running but cannot be cancelled - only a "
                    f"ThreadedAction can be, and this is not one.")
        flag.set()
        return (f"asked {name} to stop. It unwinds at its next wait, so "
                f"get_action_result for how far it got.")

    def describe_keymap(self) -> str:
        # The version heads it because the skill checks it there (issue
        # #191): an uploaded skill is a snapshot of one version's API, and
        # this is the first call either of its jobs makes that is cheap,
        # read-only and carries no token. On the main thread because it may
        # fill the focus snapshot the key dispatch reads (issue #196).
        described = self.ui.on_main_thread(self.keymap.describe_keymap)
        return f"Keyhac {keyhac.__version__}\n\n{described}"

    def read_config(self) -> str:
        """The operator's whole `config.py`."""
        return self._read_file(self.keymap.config_path)

    def write_config(self, source: str) -> str:
        """Replace `config.py`, having been asked to.

        **A separate tool from `write_extension`, deliberately.** The two have
        different blast radii and the tool list is where that should be
        visible: a module in `extensions/` is inert until something names it,
        while `config.py` runs at every start and is what stops working if it
        is wrong - taking the operator's key bindings with it. Folding both
        into one call would hide that behind an argument.

        It is also the one thing here that **outlives the endpoint's hour**.
        Everything else an agent does expires with the window; a key binding
        written here keeps working, which is the point of writing it and worth
        saying out loud.
        """
        return self._write_file(self.keymap.config_path, source, "config.py")

    def list_extensions(self) -> str:
        """Every `.py` in `extensions/`, and what each one holds.

        The file view, where `list_actions` is the runnable view. They differ
        on purpose: a helper module split out beside an action has no class to
        run and never appears in the other list, which makes it invisible to
        anything trying to maintain the pair.
        """
        directory = self.keymap.extensions_dir
        files = sorted(e for e in _listdir(directory) if e.endswith(".py"))
        if not files:
            return f"no .py files in {directory}"

        classes = {}
        for action in extensions.discover(directory):
            classes.setdefault(action.module, []).append(action.class_name)

        lines = [f"files in {directory}:"]
        for entry in files:
            module = entry[:-3]
            try:
                size = os.path.getsize(os.path.join(directory, entry))
            except OSError:
                size = 0
            if module in classes:
                note = ", ".join(classes[module])
            elif entry.startswith("_"):
                note = "helper - not offered as an action"
            else:
                note = "no ThreadedAction subclass"
            count = len(_import_warnings_of(os.path.join(directory, entry)))
            if count:
                note += f" - {count} import(s) outside the public API"
            lines.append(f"{entry}  {size} bytes - {note}")
        return "\n".join(lines)

    def _module_path(self, name: str) -> str:
        """`<extensions>/<name>.py`, or raise if `name` is not a module name.

        The same fence both ways: an importable name has no separator and no
        `..` in it, so validating it as an identifier confines reads and writes
        to the directory by construction.
        """
        if not isinstance(name, str) or not name.isidentifier() \
                or keyword.iskeyword(name):
            raise ValueError(
                f"{name!r} cannot be a module name. Pass the bare name - no "
                f"directory, no .py - and make it importable: letters, digits "
                f"and underscores, not starting with a digit.")
        return os.path.join(self.keymap.extensions_dir, name + ".py")

    def _read_file(self, path: str) -> str:
        try:
            size = os.path.getsize(path)
        except OSError as error:
            return f"could not read {path}: {error}"
        if size > MAX_SOURCE:
            # Refused rather than truncated, because the caller's next move is
            # a whole-file write: half a file read is how you lose the other
            # half.
            return (f"{path} is {size} bytes, over the {MAX_SOURCE} this "
                    f"returns. Refusing rather than truncating: the write "
                    f"tools replace whole files, so acting on half of one "
                    f"would drop the rest. Ask the operator to edit it by "
                    f"hand.")
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read()
        except OSError as error:
            return f"could not read {path}: {error}"

    def _write_file(self, path: str, source: str, what: str) -> str:
        """Replace ``path`` with ``source``, which must parse, keeping a
        backup. The file keeps its own last byte: whether it ended with a
        newline is invisible in a read (#301), so whatever the caller sent at
        the very end is set to match the file it replaces."""
        try:
            compile(source, path, "exec")
        except SyntaxError as error:
            return (f"nothing written: that source does not parse - "
                    f"{error.msg}, line {error.lineno}. The file on disk is "
                    f"untouched; send the whole file again.")
        try:
            permissions.ensure_private_dir(os.path.dirname(path))
            previous = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as handle:
                    previous = handle.read()
                source = _keep_final_newline(previous, source)
                permissions.copy_private(
                    path, path + time.strftime(".bak-%Y%m%d-%H%M%S"))
                _prune_backups(path)
            with permissions.open_private(path) as handle:
                handle.write(source)
        except OSError as error:
            return f"nothing written: {error}"

        summary = _change_summary(previous, source)
        logger.info(f"Wrote {path} ({summary}).")
        reply = f"wrote {what} ({summary})."
        warnings = extensions.import_warnings(source)
        if warnings:
            reply += ("\n\nIt works, but what it imports is not all public API:\n"
                      + "\n".join(f"- {warning}" for warning in warnings))
        return reply

    def read_extension(self, name: str) -> str:
        """The whole of one module in `extensions/`.

        The counterpart `write_extension` needed and did not have. That tool
        replaces a file rather than patching it, so an agent asked to change an
        action it has not read has to reconstruct the module from its own
        guess - and what it did not guess is gone, quietly, with only the
        backup to show for it. Read-then-write is the only safe shape, and this
        is the read.
        """
        path = self._module_path(name)
        if not os.path.exists(path):
            return self._no_module(name)
        return self._read_file(path)

    def _no_module(self, name: str) -> str:
        """What a tool says about a module that is not there.

        With the directory listed, because the near-misses are what this is
        usually hit by: a module addressed by its class name, or by the name it
        had before it was rewritten.
        """
        modules = sorted(
            entry[:-3] for entry in _listdir(self.keymap.extensions_dir)
            if entry.endswith(".py"))
        return (f"no {name}.py in {self.keymap.extensions_dir}"
                + (f". There is: {', '.join(modules)}" if modules
                   else " - the directory is empty."))

    def write_extension(self, name: str, source: str) -> str:
        """Save a module into ``extensions/``, while the window is open.

        **The module name is the fence.** An importable name has no separator
        and no ``..`` in it, so validating it as a Python identifier confines
        the write by construction - there is no list of dangerous characters to
        keep complete, and no path to normalise and re-check.

        **Syntax is checked before the file is touched.** A truncated transfer
        would otherwise replace a working action with one that cannot be
        imported, and the operator would meet it as a config that stopped
        loading. Refusing costs the model one retry and costs them nothing.
        """
        try:
            path = self._module_path(name)
        except ValueError as error:
            return f"nothing written: {error}"

        # The console line _write_file logs is the audit trail, and it answers
        # the one thing these tools add that pasting did not: a file can arrive
        # without appearing in the conversation. An operator who sees a module
        # they did not ask for scroll past has been told.
        result = self._write_file(path, source, path)
        if result.startswith("wrote "):
            return result[:-1] + " - start_action picks it up as soon as it "\
                                 "is named, no reload needed."
        return result

    def delete_extension(self, name: str, keep_backup: bool = True) -> str:
        """Retire a module from `extensions/` - by renaming, never unlinking.

        **The same move `write_extension` already makes on every replace**,
        applied to the last version instead of a superseded one: the file goes
        to a timestamped `.bak-` beside itself, under the same five-deep bound.
        The argument for keeping backups there holds harder here - a replaced
        module at least leaves its successor to read the intent off, and a
        deleted one leaves nothing - so this must not be the single operation
        that cannot be walked back.

        **`config.py` is untouched, and that is where a delete can still
        hurt.** A module the operator has bound to a key is imported by their
        file at every load, so removing it stops that file loading - and the
        failure surfaces as key bindings that quietly stopped working, well
        after this call and nowhere near it. Doing it anyway and *saying so* is
        the right shape: their file is edited by `write_config`, with them in
        the conversation, not as a side effect of tidying `extensions/`.

        **Live state is deliberately left alone.** A class already imported
        keeps running out of memory, so an action started before this stays
        readable through `get_action_result` and stoppable through
        `cancel_action`, and the operator's key goes on working until they
        reload. Nothing here is trying to make the deletion take effect faster
        than the file system says it did.

        **`keep_backup=False` moves it to the Trash (#250).** An authoring
        session has no other way to remove a file, so a probe it wrote would
        otherwise leave a `.bak-` the operator never asked for. The module and
        every backup of it go to the OS Trash (the Recycle Bin on Windows):
        out of `extensions/`, and still something the operator can put back,
        so whose module it was - and when it was made - does not need telling.
        (It used to erase only a module created since the server started,
        judged by creation time, which a VM's shared folder reports as 0 and
        a fresh checkout of the user's own dotfiles reports as new.) Where
        the Trash cannot take it - a network share, a volume without one -
        it falls back to the rename and the reply says why.
        """
        try:
            path = self._module_path(name)
        except ValueError as error:
            return f"nothing deleted: {error}"
        if not os.path.exists(path):
            return self._no_module(name)

        trash_refused = None
        if not keep_backup:
            try:
                self._trash(path)
            except OSError as error:
                trash_refused = str(error) or type(error).__name__
            else:
                return self._trash_backups(name, path)

        backup = path + time.strftime(".bak-%Y%m%d-%H%M%S")
        try:
            # replace() rather than rename(): the suffix has one-second
            # resolution, so writing a module and deleting it inside the same
            # second collides - and on Windows rename() would raise there,
            # turning a bounded loss (one backup of two, holding versions a
            # second apart) into a refusal.
            os.replace(path, backup)
        except OSError as error:
            return f"nothing deleted: {error}"
        _prune_backups(path)

        # Same reason write_extension logs: a file can leave the directory
        # without appearing in the conversation, and the console line is what
        # tells the operator watching it that one did.
        logger.info(f"Deleted {path} (kept {os.path.basename(backup)}).")
        refused = ""
        if trash_refused is not None:
            others = len(_backups_of(path)) - 1
            refused = (f" keep_backup=false could not move it to the Trash "
                       f"here ({trash_refused}), so it was renamed instead"
                       + (f"; {others} older backup(s) also remain."
                          if others > 0 else "."))
        return (f"deleted {name}.py - kept as {os.path.basename(backup)} "
                f"beside it, so renaming that back undoes this."
                + refused + self._config_mentions(name))

    def _trash(self, path: str) -> None:
        """Move ``path`` to the Trash, or raise OSError saying why not."""
        app_control = getattr(self.keymap, "app_control", None)
        if app_control is None:
            raise OSError("no Trash is reachable from here")
        app_control.move_to_trash(path)

    def _trash_backups(self, name: str, path: str) -> str:
        """After the module went to the Trash: every backup of it too.

        Every one, whatever its age, so the rule is simple to state and leaves
        nothing behind in `extensions/`. That includes the backup of an earlier
        module that had the same name.
        """
        moved = kept = 0
        for backup in _backups_of(path):
            try:
                self._trash(backup)
                moved += 1
            except OSError:
                # Housekeeping, as in _prune_backups: the module is gone.
                kept += 1

        logger.info(f"Moved {path} to the Trash, with {moved} backup(s).")
        return (f"deleted {name}.py with no backup beside it: it went to the "
                f"Trash, with {moved} backup(s) of it, where the operator can "
                f"put them back."
                + (f" {kept} backup(s) could not be moved and remain."
                   if kept else "")
                + self._config_mentions(name))

    def _config_mentions(self, name: str) -> str:
        """A warning to hang off a delete when `config.py` names the module.

        Searched rather than parsed, and deliberately loose: `import thing`,
        `from thing import Action` and a `thing.Action()` on a binding line are
        all the same signal, and the two errors are not symmetric. A false
        positive costs a sentence the model reads and drops; a false negative
        costs the operator a `config.py` that stops loading, hours later.
        """
        try:
            with open(self.keymap.config_path, encoding="utf-8") as handle:
                source = handle.read()
        except OSError:
            return ""
        if not re.search(rf"\b{re.escape(name)}\b", source):
            return ""
        return (f" NOTE: config.py mentions {name}, so it is probably importing "
                f"what is no longer there - the operator's next reload would "
                f"fail and take their key bindings with it. Read it and offer "
                f"to take those lines out.")

    def reload_config(self) -> str:
        # Cached instances are deliberately *not* dropped here. Staleness is
        # already handled a better way - the loader re-imports whenever the
        # file's mtime moves, which covers a hand edit as well as a
        # write_extension - and dropping them would take a *running* action out
        # of cancel_action's reach, since that reaches it by looking the name up
        # again. A reload should not cost the operator the stop button.
        #
        # The verdict comes first (issue #197). A reload that loaded and one
        # that did not used to differ only in whether a traceback appeared
        # somewhere in the log, so every reader had to infer success from the
        # absence of an error line. The log stays below it as the detail,
        # without the DEBUG lines - the modifier release configure() sends
        # first, every time - which stay in the console.
        with _captured_log(level=logging.INFO) as captured:
            loaded = self.ui.on_main_thread(self.keymap.configure)
        said = [line for line in captured.getvalue().strip().splitlines()
                if line.strip() and line != _LOADING]
        if loaded is False:
            verdict = ("FAILED to load - the previous key tables are still "
                       "active. Fix the error below and reload again.")
        else:
            verdict = "loaded"
        return "\n".join([verdict] + (["", *said] if said else []))


#: What configure() logs on every reload, as _captured_log formats it - the
#: one line of the log that says nothing about this reload in particular.
_LOADING = "INFO [keyhac.Keymap] Loading configuration script."


#: Timestamped backups kept per module.  Enough to walk back through a fix loop
#: that went wrong, few enough that `extensions/` stays readable - they land in
#: the directory the operator opens to read their own actions.  Not a `.py`, so
#: nothing importable is being left behind.
_BACKUPS_KEPT = 5


def _keep_final_newline(previous: str | None, source: str) -> str:
    """``source`` ending as ``previous`` did: with one newline or without.

    An agent reads a file as text and cannot see whether its last line ended
    in a newline, so a whole-file write would otherwise flip that byte on a
    guess (#301). Only the very end is touched, and only when there is a
    previous file to follow; the lines themselves are what was sent."""
    if not previous or not source:
        return source
    if previous.endswith("\n") and not source.endswith("\n"):
        return source + "\n"
    if not previous.endswith("\n") and source.endswith("\n"):
        return source[:-1]
    return source


def _backups_of(path: str) -> list[str]:
    """The paths of one module's backups, oldest first."""
    prefix = os.path.basename(path) + ".bak-"
    directory = os.path.dirname(path)
    try:
        return [os.path.join(directory, entry)
                for entry in sorted(os.listdir(directory))
                if entry.startswith(prefix)]
    except OSError:
        return []


def _prune_backups(path: str) -> None:
    """Drop all but the newest :data:`_BACKUPS_KEPT` backups of one module.

    Sorted by name, which is chronological: the suffix is a fixed-width
    timestamp.  Deleting our own backups only - the glob is anchored to this
    module's path.
    """
    prefix = os.path.basename(path) + ".bak-"
    directory = os.path.dirname(path)
    try:
        backups = sorted(entry for entry in os.listdir(directory)
                         if entry.startswith(prefix))
        for stale in backups[:-_BACKUPS_KEPT]:
            os.remove(os.path.join(directory, stale))
    except OSError:
        # Housekeeping: a backup that will not delete is not a reason to fail
        # the write that has already succeeded.
        pass


def _change_summary(previous: str | None, source: str) -> str:
    """What the console reports about a write: new, unchanged, or +N/-M."""
    if previous is None:
        return f"new, {len(source.splitlines())} lines"
    if previous == source:
        return "unchanged"
    added = removed = 0
    for line in difflib.unified_diff(previous.splitlines(), source.splitlines(),
                                     n=0, lineterm=""):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return f"+{added}/-{removed} lines"


#: Ceiling on what one run hands back. A run that logs a line per row over
#: hundreds of rows would otherwise fill a context window with the middle of
#: its own progress bar; the tail is where the failure is, so that is the end
#: that is kept.
MAX_CAPTURE = 20_000

#: Captures currently collecting, and the lock around installing the stream
#: tee. Global rather than per-thread on purpose: an action's `starting()` and
#: `finished()` run on the loop thread while `run()` runs on this one, so a
#: thread filter would drop exactly the two halves that report what happened.
#: The cost is that two runs overlapping - possible now that the action pool
#: has more than one worker - each see the other's lines. Interleaved context
#: beats the previous behaviour, which was the model seeing none of it.
_captures: list = []

#: Guards the stream swap only. The list itself needs no lock - append and
#: remove are atomic - but two runs starting together could both believe they
#: were the first and install a tee over a tee.
_captures_lock = threading.Lock()


class _Bounded:
    """A buffer that keeps the last MAX_CAPTURE characters and says so.

    Written from more than one thread - the handler on the root logger hears
    every thread that logs - and read from the one answering the model, so
    the parts, the size and the count of dropped characters change together.
    """

    def __init__(self):
        self._parts: list[str] = []
        self._size = 0
        self.dropped = 0
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            self._parts.append(text)
            self._size += len(text)
            while self._size > MAX_CAPTURE and len(self._parts) > 1:
                gone = self._parts.pop(0)
                self._size -= len(gone)
                self.dropped += len(gone)
        return len(text)

    def getvalue(self) -> str:
        with self._lock:
            body = "".join(self._parts)
            dropped = self.dropped
        if dropped:
            return (f"[{dropped} earlier characters dropped - this is the "
                    f"tail of the run]\n{body}")
        return body


class _Capture(logging.Handler):
    def __init__(self, buffer):
        super().__init__()
        self.buffer = buffer

    def emit(self, record):
        self.buffer.write(self.format(record) + "\n")


class _Tee:
    """`sys.stdout`, plus every active capture.

    Wraps rather than replaces, because print() must keep reaching the console
    window - the operator watching it is not who this change is for.
    """

    def __init__(self, wrapped):
        self._wrapped = wrapped

    def write(self, text) -> int:
        for buffer in tuple(_captures):
            buffer.write(str(text))
        return self._wrapped.write(text)

    def flush(self) -> None:
        self._wrapped.flush()

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name):
        return getattr(self._wrapped, name)


class _captured_log:
    """Collect what a config reload produced, to hand back to the model.

    The reload twin of `desktop_io.capture`, which does the same collecting
    for action runs and files the result in a run record; a reload is
    synchronous and leaves no record, so this hands the buffer straight back
    to the one call that asked. The reason is the same: a tool answering
    "reloaded"/"failed" leaves the operator copying tracebacks out of the
    console window, which is the manual step it exists to remove.

    - **print()**, which the shipped config.py template teaches on the same
      line as the logger. Collected by teeing sys.stdout/sys.stderr rather
      than redirecting them, so it still reaches the console as well.
    - **Loggers outside the `keyhac` tree** - what `getLogger(__name__)` in a
      module under `extensions/` produces. The handler sits on the root
      logger. That does sweep in every library the reload imports, which is
      the intended trade: a urllib retry storm is part of what went wrong.
    - **Subprocess stderr** is out of reach here as everywhere: a child
      process writes to the real file descriptor, not to Python's
      `sys.stderr`, so no stream wrapper sees it. On the action-run side
      `desktop_io.capture.subprocess_detail` surfaces it from the exception.
    """

    def __init__(self, level: int = logging.NOTSET):
        self.level = level

    def __enter__(self) -> "_Bounded":
        self.buffer = _Bounded()
        self.handler = _Capture(self.buffer)
        self.handler.setLevel(self.level)
        self.handler.setFormatter(
            logging.Formatter("%(levelname)s [%(name)s] %(message)s"))

        # Our own access log is not part of what the reload said, and a call
        # arriving on another connection while this one runs would otherwise
        # come back as if it were.
        self.handler.addFilter(lambda record: record.name != logger.name)

        # Both, and it is not belt-and-braces. `keyhac` is configured with
        # propagate=False (core/log.py), so a record from the documented
        # getLogger() never reaches root - attaching only there captured
        # nothing, which is what the tests caught. Because it does not
        # propagate, nothing is emitted twice either: keyhac records stop at
        # the keyhac handler, everything else - an extensions/ module's
        # getLogger(__name__), a library - arrives at root.
        self.loggers = (logging.getLogger(), logging.getLogger("keyhac"))
        for target in self.loggers:
            target.addHandler(self.handler)

        # A root handler only sees what root's level admits, and the default is
        # WARNING - which would have dropped every logger.info() an action
        # writes. INFO rather than DEBUG on purpose: DEBUG here would pull in
        # the debug chatter of every library the action imports, and the model
        # is reading this.
        self._level = self.loggers[0].level
        if self._level == logging.NOTSET or self._level > logging.INFO:
            self.loggers[0].setLevel(logging.INFO)

        with _captures_lock:
            _captures.append(self.buffer)
            if len(_captures) == 1 and not isinstance(sys.stdout, _Tee):
                self._streams = (sys.stdout, sys.stderr)
                sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)
            else:
                self._streams = None
        return self.buffer

    def __exit__(self, *exc) -> None:
        for target in self.loggers:
            target.removeHandler(self.handler)
        self.loggers[0].setLevel(self._level)
        with _captures_lock:
            try:
                _captures.remove(self.buffer)
            except ValueError:
                pass
            if self._streams is not None and not _captures:
                sys.stdout, sys.stderr = self._streams
