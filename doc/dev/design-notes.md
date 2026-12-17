# Feature design notes

Per-feature design decisions and the subtle behaviors deliberately carried over from
the predecessors (keyhac-win 1.83 / keyhac-mac 1.68 — the frozen feature references).
Keyhac2 targets the **union** of both feature sets; the few remaining gaps are
tracked as GitHub issues (migemo matching, cron/periodic API, i18n,
rich clipboard formats).

## Deliberate ports of subtle behaviors — do not "simplify" these

- `KeyCondition` hashes by vk only, with an L/R-agnostic `__eq__` — the dict-lookup
  trick behind side-agnostic matching.
- Output resolves modifiers to **left-side** physical keys (`force_LR`).
- User modifiers are never physically emitted (except during replay). The Win keys
  are refused as user modifiers rather than made an exception to this — see below.
- An unmatched key-down leaving multi-stroke mode is still consumed (no stray
  keystroke leaks into the app).
- Errors in user callables pass the key through — typing keeps working on a broken
  config.
- A lone held Win/Alt is fenced with a Ctrl tap on Windows, so the OS does not read
  it as a tap on the key itself — see below.
- A key **up** does not re-read the focus. It is matched by the tables its key
  down chose, `U-`, `O-` and user-modifier ups included, and `keymap.focus`
  stays the key down's snapshot until the next down *(decided 2026-10-17, issue
  #150)*. Re-reading used to let a key whose own down moved the focus (Tab, or
  Alt+Tab's Tab before the Alt up) have its up matched by the destination's
  tables. It also doubled the focused-element reads, and on Windows each one
  costs the application in front 2–3 ms of CPU. The one up that does read is
  the first event after `configure()` has emptied the tables (the up of the key
  that reloaded the config), which would otherwise meet an empty table.
- On Windows the focused element is read on every key down, and its first read
  into a Chromium process can be answered at the window level. That first
  `GetFocusedElement` is what switches Chromium's accessibility on, and until its
  tree is built Chromium answers with the root `Pane()`. So the first key after
  that can be matched at window level, once per Chromium process. The next key
  reads the real element, compares it as different, and rebuilds the path.
  This is a race that usually loses: PR #187's runs scored 11/12 on most and
  12/12 on one. Accepted rather than worked around. Waiting for the tree inside
  the hook would cost the first key far more than a miss does.
- Three upstream keyhac-mac hook bugs are intentionally *fixed* in the mac hook port —
  see the module docstring of `desktop_io/platform/mac/hook.py`. The third (fresh real
  input overtaking re-posted deferred reals during the flush window) was found by the
  ordering verification in [testing.md](testing.md).

## The public API stays thin

Keyhac has no separate API layer between a `config.py` and the core, and should
not get one. A config uses the core's own classes. New API should keep what sits
between the two thin.

**Why not XeFM's layer.** XeFM has `xefm.user_api`, a layer an extension must go
through, and it fits that product. XeFM's value is the file manager's existing
features. Those features will keep changing, and the layer stops those changes
from breaking the API. Keyhac's core is small and customization is the product,
so the same layer would only be a second surface to maintain. When comparing the
two projects, judge each piece of XeFM's API machinery against this difference
rather than porting it.

**What tells public from internal, without a layer:**

- **`keyhac.__all__` is the list of what can be imported.** Its order is
  `doc/config-api.md`'s. `tools/public_api.py` derives the reference's lists from
  it, and `tests/test_public_api.py` fails if they or the skill's import lists
  disagree.
- **A leading underscore marks a member as not public.** It means the same to a
  person, a checker and an AI, and it needs no machinery of its own. Some members
  are still public only in the naming sense, with a `lazydocs: ignore` line hiding
  them from the docs.
- **`preview` and `deprecated` are marks on one API**, not on the whole surface. A
  new API can ship as Preview without being frozen the day it ships, and a
  deprecated one keeps working and says so.

The major version carries compatibility, so there is no `API_VERSION`. An API
snapshot fits this design, because it checks the existing API and adds no layer.

**Renames do not wait for 3.0.** Once `deprecated` exists, a member moves to
`_name` during 2.x, and its old name stays as a deprecated alias until the next
major release. That keeps to the additive-only policy, because existing configs
keep working.

`@preview` and `@deprecated` are in `desktop_io/api_marks.py`, and
`tests/data/api_snapshot.txt` holds the surface still: one line per public item
with its signature and status. `tests/test_api_snapshot.py` fails on any difference,
and `make api-snapshot` refuses a breaking change within a major version. An
extension or a config that imports something internal still works, and the MCP
tools that write or list it say so (`extensions.import_warnings`). Keymap's wiring
has moved to `_name`, its old names kept by `deprecated_alias`, which also covers
assigning to them and overriding them in a subclass.

**Callbacks never gain arguments.** A new fact reaches a callback as an attribute of
an object it is already passed, never as an extra positional argument, because one
more argument breaks every callback written for the current ones. This holds for
every new callback. The existing positional ones wait for the next major
([next-major.md](next-major.md)). `custom_condition_func` and `on_chosen` are
checked when they are handed over, and a function that cannot take its arguments
is logged then rather than failing when the key is pressed.

## Why a Windows key cannot be a user modifier

`define_modifier` refuses `LWin` / `RWin`. The reason is that consuming a key-down
does not take the key away from everything.

The Windows sample configuration nevertheless reaches User0 through the Win key, via
`replace_key("LWin", 235)` — the route keyhac-win always took, and one the refusal
does not close. That is deliberate, not an oversight: `define_modifier` promises a
modifier nothing outside Keyhac can see, and that promise it cannot keep for a Win
key; `replace_key` promises only "this key is now that key", which is true. Windows
has no other key every keyboard can spare, so the alternative was no sample user
modifier at all. What the operator has to know is in the template's own comment: an
action under that modifier must not begin by typing `g`, and Win+L still locks.

Returning 1 from `WH_KEYBOARD_LL` keeps the Win key-down out of every message queue,
and that much works: no application receives it, and the Start menu does not open on
a tap (the shell decides that on the key-up, which is consumed too). Two things
survive it anyway.

**Win+L locks the screen.** Windows reserves that combination, like Ctrl+Alt+Del,
and resolves it before the hook chain runs, so the physical Win key is tracked
somewhere below where any program can reach. Nothing Keyhac does — consuming,
renaming through `replace_key` — changes it.

**Win+G opens the Game Bar, and it eats the keystroke.** Live findings, with
`define_modifier("LWin", "LUser0")` in effect:

- an unbound `LWin-G` opened the Game Bar, although Keyhac emits no Win key at all
  and the binding could not match (`LWin-G` parses to `MODKEY_WIN_L`, and the key
  now produces `MODKEY_USER0_L`);
- `U0-G` bound to an action typing "git status" typed **"it status"** — the injected
  `g` was swallowed as Win+G. The other letters survived: `Win+I`, `Win+T`, `Win+S`
  and `Win+A` are shell hotkeys, and those go through the path that *did* honour the
  consume.

None of this is new. All of it reproduces on keyhac-win 1.83 - the released build,
run portable with its stock configuration, on the same machine, with the Win keys
retired by `replaceKey`/`defineModifier` exactly as that configuration ships them.
Win+L locks; Win+G opens the Game Bar; and a `U0-G` bound to
`InputKeyCommand("G","I","T",...)` types "it status" there too. The same command
under a real Alt (`A-G`) keeps its `g`, which places the loss on the Win key being
held rather than on anything about the head of an injected batch. So this is not a
Keyhac2 regression; the Win key has never been fully retirable, and the sample
configuration inherits the trade rather than introducing it.

By what route the Game Bar sees the key is **not settled**. It is not the route a
bystander would take: a probe that consumes a physical key in its own low-level hook
and watches for it on the two channels open to any process — `GetAsyncKeyState` and
a raw input sink — sees nothing on either, for a Win key and for an ordinary key
alike (`tools/`-grade scratch probe, not in the suite; the same probe with the key
passed through registers on both channels, which is what validates it). So a hook
installed *after* Keyhac's, and therefore called before it, remains the most likely
explanation, and the reserved-combination path that Win+L proves exists is the other
candidate. Restarting Keyhac (making its hook the most recent) would separate them
and has not been tried.

Two dead ends, both measured:

- keyhac-win's idiom — `replaceKey("LWin", 235)` then `defineModifier(235, "User0")`,
  which is how its sample configuration reached User0 — changes nothing. It renames
  the key inside Keyhac; the physical event is identical.
- Injecting a Win key-up at the head of each batch *does* fix it, and does not open
  the Start menu. It was implemented and then dropped: it makes a user modifier emit
  an unmatched key-up, which is a hole in the invariant above, and it leaves the OS
  believing the key is released while the user is still holding it. A modifier that
  is invisible to applications but not to the shell is not what `define_modifier`
  promises, so the key is refused instead of patched around.

keyhac-win refused *every* key that already was a modifier. Keyhac2 refuses only the
Win keys: the rest of that rule would break `define_modifier("RAlt", "RUser0")`,
which migrated keyhac-mac configurations use. Redefining a modifier is reported at
INFO rather than refused — legitimate, but it costs that key its modifier
everywhere, so the sample no longer demonstrates the feature that way.

Related, and a separate problem — about *real* Win/Alt, not user modifiers: a held
Win or Alt whose companion key Keyhac consumed reaches the OS as a lone tap, opening
the Start menu or moving focus to the menu bar. keyhac-win cancelled that with a
`VK_LCONTROL` tap, in two places, and both are ported (Windows only; macOS has no
such behavior to cancel):

- `InputContext.send_modifier_keys` taps Ctrl between its press and release loops
  whenever a lone Win/Alt is being released or taken — the transitions that
  reconciling modifiers around a batch produces.
- `Keymap._cancel_oneshot_win_alt` taps before a callable action runs and before
  entering a multi-stroke table, for actions that emit no key output at all.

A callable that *does* send keys therefore emits the tap three times, which is what
keyhac-win emitted too, and none of the three is safe to drop on its own:

```
SEND : D-LCtrl U-LCtrl                          <- before the callable
SEND : D-LCtrl U-LCtrl U-LAlt D-G ... D-LAlt D-LCtrl U-LCtrl
```

The last one is unconditional: the re-pressed `D-LAlt` is a fresh Alt-down as far as
the OS is concerned, so the user's own eventual release opens the menu bar unless
something marks it used. The middle one is the only chance a key-output assignment
gets — those never reach `_cancel_oneshot_win_alt`. The first is the only chance an
action that emits nothing at all gets. The redundancy is between the first two, and
only for the case where the callable happens to send keys, which cannot be known
before running it.

Both places ask "is a *lone* Win/Alt held?" of the emitted modifiers only — the user
bits are masked out first, because a user modifier is never sent (except in replay,
where the original key is reproduced and does count). `U0-Alt-V` on a chooser is the
case that showed why: the OS saw nothing but Alt going down and coming back up, so
without the mask the menu bar took the focus at the moment the popup appeared.

## Clipboard history

- Model from keyhac-mac (`max_items=1000`, label truncation, size quotas);
  persistence `~/.keyhac/clipboard.json`, format-compatible with keyhac-mac.
- Saves are debounced (upstream rewrote the whole JSON on every copy); flushed on
  quit and session end.
- Monitoring is poll-based on both OSes behind `ClipboardProvider.poll()`:
  sequence-number probe on Windows, `changeCount` on macOS (~1 s tick — history does
  not need 33 ms latency).
- Paste flow (the battle-tested keyhac-win shape): set clipboard → refocus target
  app → serialized `Ctrl-V`/`Cmd-V` injection. Shift-select = copy-only;
  Option(Alt)-select = the text alone.
- **Entries are `ClipboardSnapshot`s of a fixed format set** (#19): text, RTF, HTML,
  one image (PNG preferred over TIFF/DIB), files, Windows' `Preferred DropEffect`.
  Not every format, as keyhac-mac did: on Windows some are GDI handles rather than
  memory, and `GetClipboardData` on a delay-rendered format makes the source app
  render it synchronously on the main thread — the hook's thread. Reading only the
  kept set means Excel is not asked for its dozens of formats. A kept format that
  is itself delay-rendered by a hung app can still stall; that is accepted, bounded
  degradation. What is dropped sets `lossy`, which labels a text entry
  *(text only)* — formats that merely restate the kept ones (synthesized text, NS*
  aliases, shell drop views) do not count.
- **Current clipboard is tracked apart from the entries.** Choosing the entry that
  is still on the clipboard pastes without re-setting it, so nothing the history
  dropped is lost; concealed and unreadable content get a "Current clipboard" row
  that does the same. A restored Windows cut is rewritten MOVE → COPY, or pasting
  from history would move the files again.
- Rich formats are session-only under `max_session_data_size`; JSON persists
  `string` entries (format-compatible with keyhac-mac) and new `files` entries,
  which older readers skip.

## Chooser

- Async, callback-based (`ChooserAction.list_items/on_chosen`) — keyhac-win's
  blocking `popListWindow` is deliberately not carried over (its nested message loop
  was the worst reentrancy source in 1.x).
- Filtering: a pluggable `Matcher` (`keyhac/core/matcher.py`). The default is
  multi-word AND substring (keyhac-mac behavior) **unioned with Migemo**, so romaji
  finds Japanese; `WildcardMatcher` restores 1.x's `*`/`?`. Migemo only ever adds
  matches — see [Migemo](#migemo) below.
- **Two panes, one focus.** The filter field starts with it, and while it has it
  the list shows *no* selection (`ListView(allow_no_selection=True)`, puikit
  PR #126) — not the muted unfocused highlight, which still reads as a proposal.
  Down steps into the list, Up off its first row steps back out, and so does
  anything addressed to the *query*: typing a character, editing it (Backspace,
  Delete) or moving its caret (Left/Right, and their modifier forms — Ctrl for
  a word, Shift to select, Cmd for the line start on macOS — which arrive under
  the same key names, so naming the bare keys covers the derivatives). The key
  is then dispatched as usual and lands in the field, so the keystroke that got
  you there is not spent on getting there. Backspace used to do *nothing* with
  the focus in the list, which reads as the window ignoring you when the query
  is on screen with a caret in it. Home and End are the exception, and belong
  to the list: a list long enough to want a first and last row wants them for
  that. They are routed through the window's own `_navigate` rather than
  answered by the `ListView`, because every move of the selection has to update
  the screen mark too — the ListView answering them itself moved the highlight
  and left the outline on the row the selection had just left. Enter
  takes the selected row, or the top match while the field has the focus: typing
  a few letters and pressing Enter is the flow the window exists for, and making
  Enter inert there would have been a regression. A click picks a row and moves
  the focus into the list but deliberately does **not** choose it — the payload
  can be a destructive action, so choosing stays an explicit Enter.
- **Focus is marked one container at a time.** A child draws focused only if
  every container above it is focused too, and a container marks only its *own*
  direct child. The list sits inside the `Frame`, so focusing it means the page
  focuses the frame and the frame focuses the list; naming the list to the page
  marks nothing and the selection draws in the muted unfocused colour. The
  symptom was a grey highlight that turned the accent colour only while a mouse
  button was held — the press ran `focus_on_click`, which marks the frame
  correctly, and the release handler then put it back to the broken form.
- Placement: centered on the focused window, clamped to its screen; one chooser at a
  time — the same action's hotkey toggles it closed, a different chooser replaces it.
- **It closes when the user moves away from it** (`_DismissWatch` in `actions.py`).
  A chooser is transient, and nothing used to end it but Enter/Esc/the hotkey — so
  one could survive on another virtual desktop, and the hotkey then toggled closed a
  window the user could not see, which read as the chooser refusing to open. Two
  triggers: the frontmost window changed, or a click landed outside it. The first is
  one observation covering three cases — a window belongs to exactly one desktop, so
  a desktop switch necessarily changes which window is frontmost, as do an app
  switch and a window switch. It is keyed on `(pid, window title)` and deliberately
  **not** on the focus path: the macOS path runs down to the focused *element*, so
  it changes when the user Tabs between fields and would pull the chooser out from
  under them. Both triggers treat "could not read it" as "change nothing".
  **Buttons only, never the wheel.** The mouse hook fires on both, and both
  still cancel a one-shot — but macOS scrolls the window under the pointer
  without focusing it, so dismissing on a wheel turn made the chooser vanish
  whenever the user nudged a background list. Spotlight survives that; so
  does this. `InputHook`'s `on_mouse` carries `"button"` / `"wheel"` for it.
  Keyhac's **own process is also "could not read it"**: the chooser is our
  window, so the focus landing on us is the chooser's doing, not the user's —
  on macOS a click on the popup can make us the AX-focused application even
  though a borderless window cannot take key status, and the activating path
  focuses us on purpose. Without that check a click on the chooser could close
  it, and an activating chooser would have closed itself on its first tick.
  Dismissal never refocuses anyone — the user moved away on purpose.
- Polled (250 ms, only while one is open) rather than pushed: the native
  notifications differ per OS (`NSWorkspaceActiveSpaceDidChange`,
  `SetWinEventHook(EVENT_SYSTEM_FOREGROUND)`) and would be two platform-layer
  implementations, while `FocusProvider.get_focus()` already runs on every key
  down — a user typing pays it faster than the watch does.
- An armed multi-stroke prefix does **not** get the same treatment yet: it still
  survives a desktop or application switch. Same bug class, undecided.
- **It does not take OS keyboard focus** (discussion #112). It used to, which was not
  a decision anybody made — it is what a secondary PuiKit window does by default —
  and three things followed from it, all now gone: the console came to the front
  alongside it (activation is app-scoped, and macOS 26 refuses
  `activateWithOptions:` for self-activation, so there is no narrower call);
  reopening could jump to another Space, because the OS follows the app's frontmost
  window; and pasting needed a 150 ms settle delay because the target application
  was deactivated and reactivated around it. `ChooserAction.activates = True` opts
  one source back into the old behavior, with the old costs.
- **Not taking focus is not the same as not being clickable**, and on macOS being
  both takes a specific window kind. `activates=False` alone stops the window
  taking focus *when it opens*; it does not stop a **click** activating the
  application — borderless prevents a window becoming key, not the app coming
  forward. That was a real defect: clicking the chooser deactivated the window
  underneath and the paste then had nowhere to go. The window is a PuiKit
  window PuiKit builds for `overlay_input="mouse"` (puikit PR #126): clicks reach
  it, the application is never activated, and the target keeps its focus, caret
  and selection. `WS_EX_NOACTIVATE` already refuses both on Windows, so the flags
  are inert there. `frameless` goes with them: the panel's mask forces a title
  bar (a borderless panel cannot become key), and `frameless` is what hides it
  again and puts the content rect back to the frame rect. All of these travel
  with `activates` rather than being separately settable, so no caller can ask
  for a combination that does not work.
- **IME composition in the filter field is given up, deliberately** *(decided
  2026-08-26)*. Composition follows OS keyboard focus, so a window that does not
  take it cannot host an input method — no hook can substitute, because a hook
  sees physical keys and not what an IME would make of them. Migemo is the
  answer instead: romaji reaches Japanese candidates, and for a filter field it
  is arguably the faster route anyway (`gijiroku` against ぎじろく plus a
  conversion). That is why `pymigemo` is a hard dependency and not an extra.
  The alternative was live and was declined: PuiKit's `overlay_input="keyboard"`
  gives a window that *is* key while the app stays inactive — the Spotlight
  shape, in which an input method does work — but it is macOS-only, it means
  dropping the hook route there (a key window gets the keystrokes itself, and
  both paths at once double every character), it takes key status away from the
  window being pasted into, and it would leave the two OSes with different
  input paths. Not worth it for what Migemo already covers.
- **The key tables come before the grab** *(decided 2026-10-15, issue #155)*.
  The grab used to outrank every table, so a configuration's bindings did not
  exist inside the chooser — a global `MOD-J` → `Down` typed a `j` into the
  filter, and the user had to switch mental keymaps for one window. Now, while a
  grab is up, the tables are matched against a stand-in focus
  (`ui.keyroute.chooser_focus()`: app `Keyhac`, title `Chooser`, path
  `/Keyhac/Chooser`), and `InputContext._flush` diverts non-modifier key output
  and text to the grab instead of the OS. Everything a binding can be works:
  remaps, functions, multi-stroke prefixes, user modifiers. Only a key no table
  binds reaches the chooser's own handling.
  - **Only the tables move.** `keymap.focus` stays the real focus, and so does
    everything that acts on a window — `get_active_window()`, window actions,
    IME, UI reads, MCP. A function bound to a key and run inside the chooser
    pastes, moves windows and toggles the IME of the application underneath,
    which is where those things live. The alternative — every focus read
    answering "the chooser" — would make the chooser's own dismiss-watch, its
    caret anchoring and its paste act on itself.
  - **Output the chooser cannot take is dropped**, not sent to the OS: `Ctrl-S`
    from a binding has no chooser event, and the application underneath is the
    one place it must not land. Text output carries no key code, so it is not
    limited to ASCII — `InputText("議事録")` fills the filter.
  - **Modifier keys and the mouse still reach the OS.** The OS saw the physical
    modifiers go down and has to see them restored; on Windows that same
    reconciliation carries the Ctrl tap that keeps a lone Alt from opening the
    menu bar underneath. A key the chooser itself handles gets that tap too
    (`_cancel_oneshot_win_alt`), which the grab used to skip.
  - **An unexpected error consumes the key** while a grab is up, rather than
    passing it through — passing through is what would leak it into the
    application underneath.
  - **The chooser's own promises survive app-specific bindings.** The key that
    opened a chooser closes it, and another chooser's key replaces it — but a
    chooser bound only in one application's table is not bound under the
    stand-in focus. `_push_modal_input`'s `passes_through` is therefore asked of
    what the *real* focus's tables bind a modified key down to, when the
    chooser's tables bind nothing; the chooser answers True for a
    `ChooserAction`.
  - This retires the earlier "only those keys" rule, whose reason was that a key
    bound to `Left` would have sent `Left` to the application underneath. With
    the output diverted, that `Left` reaches the chooser.
- The keystrokes arrive through the key hook instead — `Keymap._push_modal_input`
  plus `keyhac/ui/keyroute.py`. That route carries letters, digits, space and the
  named keys, and — through `InputHook.char_for_key` — every digit and
  punctuation mark the active layout produces. That last part is not a table of
  our own: a vk does not say which glyph it makes, and Keyhac's per-layout tables
  map names to codes rather than codes to glyphs, so the OS is asked instead
  (`NSEvent.eventWithCGEvent_(...).characters` on macOS, `ToUnicodeEx` on
  Windows) — the same translation it performs for a real keystroke, so it follows
  whatever layout is selected. Without it the filter field could not type `.` `/`
  `-` `_` `@` at all, which for clipboard history full of paths and URLs is most
  of what one would filter on. What the route still cannot carry is an input
  method, ever. Composition follows OS
  keyboard focus: IMM32 delivers `WM_IME_*` only to the focused HWND and
  `NSTextInputClient` serves only the key window. That is why Migemo is part of the
  default matcher rather than an option — for a localised list it is what makes the
  filter reach the rows.
- Pushing a grab disarms any armed multi-stroke prefix. Inside the grab,
  prefixes work as anywhere else — they are the tables' business, and the
  tables come first.
- **Esc precedence.** `_on_key_event` normally offers Esc to a running `ThreadedAction`
  before the key tables. While a grab is up it does not: Esc there means "close this
  window", and the window is what the user is looking at.

## Candidate sources

- The base class is `CandidateSource`, not `Source`. `from keyhac import *` is
  flat, and a config writes `class Branches(CandidateSource)` with no
  surrounding call to say which kind of source is meant. `ChooserPage` keeps the
  short name because it is only ever written inside `ShowCandidates([...])`,
  where the context is right there — the test is whether the name appears
  somewhere that supplies its own context, not whether the word is generic.
- **A source is a value, not a subclass** (`keyhac/core/source.py`). While the
  only way to offer a new kind of row was to override `list_items`, every new
  capability cost an action class *and a hotkey to reach it* — and the hotkey
  is the scarce resource, not the code. As values, several sources go into one
  window and one key reaches all of them, with one incremental search across
  the lot.
- Two things get named separately: **what the rows are** (`candidates()`,
  rebuilt on every invocation, because anything read from the screen is stale
  the moment it is cached) and **what choosing one does** (`on_chosen()`,
  declared once per source because rows from one source almost always do the
  same kind of thing). `Candidate.action` overrides it for a row that differs —
  which is what a unified window needs, since Enter there has to mean whatever
  *that* row means.
- **`name` is on the source, not the candidate.** The window shows each row's
  source beside it, and it already knows which source produced which row, so
  copying the name onto every candidate would store the same fact twice.
  `ChooserAction._collect` keeps that mapping for the life of one window.
- The badge is drawn only when there is more than one source; with one, every
  row would carry the same word.
- **The badge is a `row_factory` widget** (`keyhac/ui/candidate_row.py`), not a
  PuiKit addition. A trailing label is a reasonable thing for a list widget to
  offer in general, but *this* badge belongs to the unified window, and
  building it app-side is also the honest test of whether `ListView`'s
  `row_factory` is flexible enough. What the toolkit does not hand over with it
  is the eliding it applies to plain string rows, so the widget does its own —
  and elides the two texts independently, the label yielding only the width the
  badge needs, since clipping a long clipboard entry to fit a short source name
  would lose the part that makes the row legible.
- **The window always hands back a `Candidate`.** It used to unwrap a
  tuple-derived row back to its tuple, which meant the *window* decided how a
  row would be routed and a source that legitimately yields tuples had its own
  `on_chosen` skipped. Unwrapping for the pre-source `ChooserAction.on_chosen`
  is the action's business (`_chosen_legacy`).
- `ShowClipboardHistory` and its siblings are presets over
  `keyhac/core/sources.py`. Porting them was the point as much as the result:
  they are the sources that already existed, so if they had not fitted, the
  shape would have been wrong. The `CandidateSource` suffix on the source classes is not
  decoration — `ClipboardHistory` is already the name of the history *store*,
  and two public things with one name in a flat `from keyhac import *` is a
  trap.

## Pointing at what a row stands for

- `WindowControlsSource` has no preview (#262). A screenshot around the control
  was the plan, but Keyhac has no screen capture, and adding one means the macOS
  Screen Recording permission. Text alone says little the row does not, and the
  preview window could cover the outline, which is the actual confirmation.
- `BrowserBookmarksSource` reads menus on macOS, not files (#121). Measured from a
  signed `Keyhac.app` on macOS 27: Safari's `Bookmarks.plist`, folder and containers,
  and Chrome's data folder and `AccountBookmarks`, answer `Operation not permitted`,
  Spotlight finds no bookmarks, and reading them would take Full Disk Access, too much
  to ask for this. The menus need no new permission and read while closed, with the
  browser in the back: 9-14 ms for Safari's 14, 74 ms for Chrome's 72, up to 5 levels
  deep. Neither says the URL. Pressing an item replaces the current tab and leaves the
  browser where it was, hence New Tab first, found by its Cmd-T as no key is sent, and
  the activate last. An item's identifier, `goToFromMenuItem:` or `openBookmarkMenuItem:`,
  tells a bookmark from a command in any language. Chrome's menu has no identifier, so
  the walk tries the menu by name and then the others.
- Nothing from a menu is kept for when the browser is not running. A copy on disk would
  put a protected store where any process of the user can read it, and into whatever
  syncs `~/.keyhac`. Without a URL a kept row could not open anything by itself either.
- On Windows, `BrowserBookmarksSource` reads only the default browser. It asks
  `AssocQueryStringW` what opens `https` and compares the file name: a per-user Chrome's
  ProgId has a suffix unique to the installation, and the API saves knowing where
  Windows keeps the choice. If the default is another browser nothing is listed, as
  Chrome's rows would not be what the user asked for. If Windows gives no answer both
  are read, as a failed lookup says nothing against either. macOS still reads all three,
  each only while it runs.
- `BrowserTabsSource` lists only tabs visible in the tab bar (#121). Measured on
  macOS Chrome: narrowing a window from 739 to 696 took its tabs in the tree from
  36 to 33, and `enable_content_access` did not bring them back. Chrome's `Tab`
  menu does list the hidden ones, for what looks like one window, with long names
  elided. Using it was left out on purpose, as hidden tabs are an accepted limit.
- Moving the selection through a source that carries screen rectangles draws
  an outline over the real control (`ChooserWindow._point_at_selection`, PuiKit
  `mark_screen`). This is discussion #112's argument for `node.highlight()`
  made concrete: a row that cannot describe itself — an icon-only control
  listed by its tooltip, or by role and position — is a row whose text does not
  settle *which* one it is, and lighting the real one up is the only
  confirmation there is.
- It is also the first consumer of `Candidate.rect`, which the controls source
  fills on every row and nothing read until now.
- Rows without a rectangle clear the mark rather than leaving a stale one: a
  clipboard entry is not anywhere on screen.
- An unchanged selection redraws nothing, the mark goes on every exit the
  window has, and a platform that cannot mark logs at debug and carries on.

## A chooser is never built inside the hook callback

- `ChooserAction.__call__` runs on the hook's stack, and the engine **passes
  the key through when handling it raises** — a deliberate rule (a broken
  config must not swallow the keyboard) that turns any failure while building
  the window into the key that opened it arriving in the user's document. When
  the failure came *after* the window existed (the dismissal watch, the
  activation) the chooser was on screen **and** the "P" of `User0-P` had
  leaked, which is exactly what was reported.
- So the callback does only the cheap, certain part — the one-at-a-time
  bookkeeping, dismissing whatever is open, reading the frame to centre on —
  and hands the rest to `keymap.call_on_main_thread`. Both backends queue that
  rather than calling back on the spot, so the window is built a millisecond
  later with nothing left on the hook's stack to fail into. With no dispatcher
  wired (a library use, or a test) it runs inline, which is what every caller
  there already had.
- A press while an open is still queued is that same press twice, and there is
  no window yet to toggle: the queued open is dropped, and for the same action
  that *is* the toggle. A different action's press supersedes it — the token in
  `_pending` is what the queued callback checks before building anything.
- The failure is now the action's to report, so the deferred body logs it. The
  loop's queue drain does not catch, and the engine's catch — the one that
  would have logged it — is no longer on the stack.
- **The other reason: the callback has a deadline.** `LowLevelKeyboardProc`'s
  documentation: the callback must finish inside `LowLevelHooksTimeout`
  (`HKCU\Control Panel\Desktop`, in ms; capped at 1000 ms since Windows 10
  1709), and past it "the hook is silently removed without being called. There
  is no way for the application to know whether the hook is removed" — the
  event that overran reaches the application regardless. Its own advice is the
  shape used here: return immediately and hand the work off. Building a
  chooser is past that budget — measured: 390 ms for this module's import of
  the chooser alone on a first press, before a source is read (84 ms for a
  small menu bar, 590 ms for a heavy window's controls). macOS disables a slow
  tap in the same spirit, but *says so* (`kCGEventTapDisabledByTimeout`), which
  is why the asymmetry below is Windows-only.
- **Not reproducible on this machine, though.** A/B against a disposable
  Notepad, hook installed and consuming: stalls of 0.4, 1.5, 2, 4 and 6
  seconds, repeated, all had the consume honoured and left the hook working
  (the control key, not consumed, typed as expected each time). `LowLevelHooks
  Timeout` is unset here. The caveat is that the keys were *injected*
  (`SendInput`); a physical key may be judged differently, and the symptom was
  reported for physical ones. So: the documented hazard, not the demonstrated
  cause.
- **Neither did Keyhac 1.x customise it.** No `LowLevelHooksTimeout`, and no
  registry write of any kind, anywhere in keyhac-win; `pyauto`'s `kbhook.cpp`
  has none either and calls the Python hook synchronously inside the hook proc
  exactly as this port does. Its answer was recovery, not prevention — 1.x's
  changelog: 「キーフックが強制解除されたことを検出し、フックを再設定するように
  した」 — which is `checkSanity`, ported here as `InputHook.check_health()`.
- **So the callback times itself** (`WinInputHook.SLOW_CALLBACK_SECONDS`, 200
  ms) and warns. The sanity check recovers *after* a silent unhook; the
  warning is the only evidence available that a key which leaked was a key
  that overran, and the only notice at all *before* the recovery. It is
  Windows-only because macOS's tap reports its own timeout.
- **A hook that is given nothing looks exactly like a hook that was taken
  away**, and the sanity check cannot tell them apart: both are modifier state
  moving while no callback arrives. UIPI is the second cause. A low-level hook
  installed by a medium-integrity process is not called for input aimed at a
  *higher* integrity window, and Task Manager is one — measured on the machine
  this was reported from: Keyhac at integrity 0x2000, Task Manager at 0x3000
  and elevated. So every key typed in there was a strike, the hook was torn
  down and rebuilt over and over with nothing wrong with it, and each rebuild
  was a gap physical events flowed through — which is where the stuck Windows
  key below came from. `_foreground_is_out_of_reach()` reads the foreground
  window's integrity level on *every* strike (0.16 ms, and a strike is
  already "something looks wrong") and, above our own, calls it what it is.
  Every strike rather than the fourth: four hundred milliseconds is long
  enough to close Task Manager in, and the evidence of blindness would then
  be four ticks old while the foreground is read now. Keyhac's bindings genuinely do not work in such a window and cannot
  without running elevated: that is Windows protecting it. Calling it a force
  cancellation was the bug. "Cannot tell" counts as in reach — the hook being
  gone is the case that costs the user their keyboard.
- **An up whose down we never saw belongs to somebody else.** Suppressing the
  false positive above removed the re-install, and with it the modifier
  release that had been accidentally covering the real leak. The leak needs no
  hook failure at all: while an elevated window is in front the *down* goes to
  the OS unseen, and if the up is then consumed — and a user modifier's up
  always is, it being a key no application may see — nothing tells Windows the
  key came back up. The shortest road to it, and the one it was reported
  from: LWin as User0 with Task Manager in front, where pressing the Windows
  key opens the Start menu, the Start menu is *not* elevated, and the up
  therefore arrives at a hook that never saw the down. So the hook tracks
  which physical downs it has been shown, and a consumed modifier up with no
  down behind it is undone with an injected up (masked, as below). The
  physical up stays consumed: passing it through would hand the application
  the bare modifier event the feature promises never to send.
- **Recovery has to put the OS's modifier state back, not only ours.** The
  gap the sanity check recovers from is not symmetrical: while the hook is
  gone the physical events go straight to the OS, and when it returns the
  ones the config swallows never arrive there — a user modifier is never
  emitted, a replaced key is emitted as something else. So a *down* Windows
  received during the gap is matched by an up it will never see. Reported
  with LWin retired to User0, which is the recommended way to get a spare
  modifier on Windows: after a force-cancellation the Start menu's modifier
  stayed armed and every letter afterwards was a Win chord.
  `release_stuck_modifiers()` therefore releases every modifier
  `GetAsyncKeyState` still reports as down, right after the re-install and
  before `on_restored` resets the engine's own state. A key genuinely still
  held is released with them — this runs only where events have already been
  missed, and a modifier that has to be pressed again beats one nobody can
  find. `MASK_VK` (0xE8, unassigned, AutoHotkey's masking key) goes first
  when a Windows key is among them: a Win down followed by its up with
  nothing in between *is* the Start menu's shortcut, and the down already
  happened.
- **A secure desktop is the same blindness the other way round** (#154,
  #158). Ctrl+Alt+Del, the UAC prompt and the lock screen's password field
  run on Winlogon's desktop, and a low-level hook is not called for input
  there. The switch happens while keys are held, so the *downs* reach us and
  the ups go to the other desktop: it is the engine, not the OS, that holds the
  key. The bindings then look dead — every key is read as a chord with a
  modifier nobody is pressing — and every emitted key restores that modifier in
  the OS as well. A reload "fixed" it only by resetting the engine's state.
  Ctrl+Alt+Del reproduces it every time, since Ctrl and Alt are always down at
  the switch. Measured from a medium-integrity process (Windows 11 26200):
  `OpenInputDesktop` fails with access denied for exactly as long as the
  secure desktop has the input, and `GetAsyncKeyState` reads every key as up
  for that time and nothing held on the return. A null foreground window
  lingers 80–200 ms past the return and flickers during ordinary window
  switches, so it is not the signal. Win+L's own switch, about 280 ms before
  the lock screen proper, is the shortest seen, and the 100 ms tick catches
  it. The lock screen itself (`LockApp.exe`) is on the user's desktop, which
  is why locking alone does not reproduce it and focusing the password field
  while a key is held does. So `check_health()` resets the engine on the way
  *out*, because a reset on return leaves a tick in which an arriving key is
  read against the stale state. It releases the OS's modifiers on the way
  back, because SendInput cannot reach a desktop that is not the input one.
  The sanity check is suspended in between: GetAsyncKeyState's jump at the
  return looks exactly like modifier state moving with no callback.

## The Start menu is above every band we can reach

- **A z-order band is absolute.** `WS_EX_TOPMOST` and `SetWindowPos` sort a
  window *within* its band and cannot lift it out of one. Measured on Windows
  11 26200 with the Start menu open — which is `SearchHost.exe`'s
  `Windows.UI.Core.CoreWindow` on this build and
  `StartMenuExperienceHost.exe` on others, which is why the check is a band
  and not a name:

      the Start menu                    band 6 (ZBID_IMMERSIVE_MOGO)
      a PuiKit window / a screen mark   band 1 (ZBID_DESKTOP)

  `SetWindowPos(HWND_TOPMOST)` moved ours no further than the top of band 1.
  So a balloon under the Start menu is hidden, and there is no arrangement of
  window styles that changes it.
- **The only way up is UIAccess, and it is closed to us.** A process with
  `uiAccess="true"`, Authenticode-signed and installed under `%ProgramFiles%`,
  may create windows in `ZBID_UIACCESS` and is exempt from UIPI — it would fix
  both this and the Task Manager blindness above. But a packaged app cannot
  have it: a Desktop AppX process with uiAccess fails to launch outright
  (`UI Access is not supported for Desktop AppX processes`, 0x80070032,
  microsoft/WindowsAppSDK#1669), and Keyhac ships through the Store as an
  MSIX. The classic road is shaky too — uiAccess apps meeting every stated
  requirement are reported failing to launch on 24H2. So: accepted, not
  fixed.
- **A hidden balloon is a nuisance; a hidden chooser is a bug.** The chooser
  does not take the focus — it reads keystrokes through the key hook — so one
  opened behind the Start menu eats what the user types into the Start menu,
  invisibly. `WindowProvider.foreground_hides_our_windows()` answers whether
  the window in front is in a band above ours (`GetWindowBand`, undocumented,
  exported since Windows 8, read-only, and False on any failure), and a
  non-activating chooser refuses to open when it is. The activating path is
  exempt: taking the focus closes the Start menu, so that chooser is seen.
  Refusing to open is the whole remedy — there is nothing else safe to do
  with the key, since the alternative is a window that captures input nobody
  can see.

## An element source reads `window.element`, never `window.native`

- Both element-reading sources (`MenuItemsSource`, `WindowControlsSource`) go
  from the front window to an element. `native` is *the platform's own
  object*, and that is an AX element on macOS but the **HWND wrapper** on
  Windows — which has no `children()`, no `role()` and no `menu_bar()`. Both
  sources caught the resulting `AttributeError`, logged at debug and returned
  nothing, so on Windows the Control and Menu pages were silently empty while
  the identical code worked on macOS.
- `Window.element` is the documented bridge for exactly this ("macOS already
  holds the AX element; Windows resolves the HWND through UI Automation") and
  answers an element on both. The tests missed it because the fake window
  offered `native`, i.e. the macOS shape; they now offer the Windows one
  (`native` *is* the window) and would fail on the old code.
- Same trap, same shape as reading the menu bar from `keymap.focus`: a source
  that reaches for a platform object gets a *different* platform object on the
  other OS, and every one of these has surfaced as an empty list rather than
  an error.

## Pressing what a row stands for

- One `_press(element)` for both sources, and it asks the element which
  actions it *has* before trying any. "AXPress" is not a Windows action name
  that happens to be unavailable — it is one UIA has never heard of, and the
  Windows element logs a warning for each unknown name, so probing the pair
  blind put `Unknown UI Automation action: 'AXPress'` in the console on every
  single press. An element that cannot say is still probed in order.
- **macOS says "press" in one word; UIA needs four.** `AXPress` activates a
  button, a tab, a checkbox and a disclosure triangle alike, while UIA gives
  each its own pattern — so the list is `Invoke, Select, Toggle, Expand`, in
  the order of what a click would do: run it, else select it, else flip it,
  else open it. Measured in VS Code, which has all of them: 279 rows offer
  only Invoke, 19 only Select, 26 only Expand/Collapse, 5 only Toggle. A list
  of Invoke alone therefore refused every tab in the activity bar — the
  reported symptom was `Extensions (Ctrl+Shift+X) - 1 requires update: the
  control refused to be pressed`.
- **Focus is the last resort.** Some rows offer no press pattern at all: a
  text field, and Chromium's list items (26 in VS Code). Clicking a text field
  is how the caret gets into it, so focusing one *is* pressing it; for the
  rest it is the closest honest thing, and it beats telling the user the row
  they chose does nothing. Both platforms have `set_focus()`, so the fallback
  is portable rather than a Windows special case.
- **A chosen control is clicked, not pressed — an accessibility press is
  accepted by applications that then do nothing with it.** Measured in VS Code
  on macOS, 8/8 either way: with `AXEnhancedUserInterface` unset, `AXPress` on
  the panel's Problems tab and on the activity bar's Search returns success
  and moves nothing; with it set, the same presses switch the panel and the
  sidebar. The same holds for a plain `<button>` in a page in Chrome: pressed
  with the flag unset, its click listener never runs.
- **It is Chromium's rendered content that is conditional, not Electron.**
  Chrome's own toolbar is Views in the browser process, and `AXPress` on its
  New Tab button opens a tab with the flag unset — measured. So a chooser row
  can look like it works in Chrome, where the Control page is mostly browser
  chrome, and not in VS Code, whose entire UI is the page. That is the trap
  this fix removes: which rows work depended on which layer drew them.
- **Unset is the normal state, and the chooser must not change it.** Keyhac
  asks for that flag only through `keymap.ui.enable_content_access()`, which
  belongs to the AI integration and is off unless the operator turns the MCP
  server on — so a control press worked in a session where an Action or an MCP
  tool had touched the same application, and silently did nothing in one where
  none had. That is also why the source does not simply call it: the flag puts
  VS Code into its screen-reader-optimised rendering, which is why enabling it
  is an explicit call and never something a walk does on its own. The row said
  "press this", the press said yes, the panel did not move, and there was
  nothing to report — the silent wrong thing §3.7 exists to refuse. So
  `WindowControlsSource` clicks: it is what the row meant (the source lists
  what you could *click*) and it is the one thing no widget can accept and
  ignore.
- **What makes the click safe is the hit test**, not the rectangle. The OS is
  asked what is at the point about to be clicked and the click only goes out
  when the answer is that element or something inside it — usually something
  inside it, since the middle of a control is its label (two levels down in VS
  Code). That is what rules out the stale rectangle, the window that moved,
  the control scrolled out of sight and the popover on top, each of which
  would have clicked whatever was there instead. Everything unproven falls
  through to `_press`, so a menu item (its menu is closed, so nothing of it is
  at its rectangle) and an off-screen control keep the behaviour they had.
- **Identity, where the platform has one.** macOS AX references compare by
  `CFEqual`; Windows answers `None` to `identity_key()` — its control view is
  a real tree, so nothing pays for a runtime id — and `None == None` would
  make every element the same one. The description (place, role, name) stands
  in there.
- **The tree those rows come from is on because the key hook read the focus.**
  A freshly started Electron application exposes 13 nodes and no web area at
  all — walking it changes nothing, and neither does anything the chooser
  reads. One `MacFocusProvider.get_focus()` turns it on (measured 13 → 443,
  with `AXEnhancedUserInterface` still False), and `_check_focus_change` calls
  that on **every key down and key up**. So Keyhac has always paid for its own
  Control page as a side effect of focus tracking, one keystroke before anyone
  could open the window — which is why the page is never empty in practice,
  and why measuring "is the flag needed to *read*?" on a running system always
  answers no. `AXManualAccessibility` alone turns it on too, and unlike
  `AXEnhancedUserInterface` it does not put VS Code into screen-reader
  rendering — worth remembering if a Chromium application that has never been
  frontmost ever needs reading.
- **A control out of view is scrolled to, on the way to a click and never
  before it.** The hit test refuses to click what is not at the point, and
  "scrolled out of sight" is the one refusal the application itself can fix —
  `AXScrollToVisible`, which every Chromium node offers. Doing it while the
  *selection* moves was rejected: a list that scrolls the document you are
  reading it against changes what it is describing, which is the same reason
  `ChooserWindow` does not confirm on a row click. It also avoids the question
  it would raise — the outline is drawn from the walk's rectangle, so a scroll
  under it would leave the outline pointing at nothing. At click time the
  window is already closed and there is no rectangle left to invalidate. The
  wait for the scroll to land is hard-bounded at 150 ms because this runs on
  the event-loop thread.
- **What cannot be reached is said out loud, on screen.** A `logger.error`
  alone is exactly what "nothing happened and nothing was reported" looked
  like, because the console is not up during a keyboard flow — so the
  fallback path pops a balloon too, the way `ReportCaretAnchor` answers a
  keystroke. It goes *over* the window rather than at the control: the control
  not being where it said it was is the failure, so there is nothing to point
  at. The hit test therefore has three answers, not two — True, False, and
  **None for "this platform has no hit test"** — because reporting the third
  as the second would put a warning in front of every press on Windows.
- **The chooser cannot use content access, and that is measured, not
  squeamishness.** Turning the flag on is free and asynchronous
  (`UI.content_access`), but a *press* only starts working about two seconds
  later — 1.5 s and 2.0 s pressed nothing, 2.5 s worked. A chooser answers a
  selection immediately, so it has no two seconds to spend, and a retry loop
  is not open to it either. An action has both, which is why the verb-first
  layer is where `until=` belongs (discussion #98) and the chooser's answer is
  a click that cannot be inert in the first place.
- **One turn of the loop was not enough for our own window.** The reported
  symptom was a row *under the chooser* failing with "covered by another
  window": the window closes on its own clock — asked to close inside the key
  handler, off the screen a beat later — and until it is, it sits over the
  control the user just pointed at, which is the one window guaranteed to.
  So a covered point is looked at again three times at 50 ms rather than given
  up on. This is the chooser's own retry and not the ladder's: nothing else
  has a window of its own in front of the thing it is about to click, and
  `act.click` refusing a covered point stays a plain refusal for everybody
  else. The looks are bounded because another application's window is not
  going to move, and the user is owed the message rather than a longer wait.
- **The click waits one turn of the loop**, for two reasons that are the same
  reason: the chooser window has been asked to close but may still be on the
  screen, and it is the one thing guaranteed to be over a control the user
  just pointed at, so the hit test would find it and refuse; and choosing
  happens inside the key hook's callback, which is not where a click and a
  cross-process round trip belong. The pointer goes back where the user left
  it — parked on the control it would raise a tooltip and change what their
  next click means.

## `given`, `until` and `wait`: who causes it

The verb-first layer (discussion #98) has three ways to say "not yet", and one
question tells them apart — **who causes the thing being waited for**.

| | Caused by | You are | Repeating |
|---|---|---|---|
| `ui.wait(cond)` | someone else | a spectator | there is no act to repeat |
| `given=` | someone else | a gate | no — it only refuses to proceed |
| `until=` | **your own act** | the claim | yes, and it is the only place repeating means anything |

The test, in order: **is there an act at all?** No — `ui.wait`, and waiting is
the whole strategy because nothing you could do would help (a file appearing, a
job finishing). It returns what the condition returned, because waiting for a
thing and receiving it are one motion. **Does my act produce this condition?**
Yes — `until`, which is the definition of the act having landed, and is a
separate clause from the act only because the platform lies about success. No —
`given`, the state of the world someone else has to have arranged first.

Misplacing them fails in two shapes. A `given`-shaped condition written as
`until` **hammers a door that is not open**: `send_key("Cmd-P",
until=Appears(title="Print"))` fires Cmd-P into the download popup, again and
again, while the popup owns the front. An `until`-shaped condition written as
`given` waits for something nothing has yet caused, and times out.

### One vocabulary, three slots — and the one value that is not portable

All three take the same two types: a zero-argument callable, or one of the
values. That is deliberate — the values compose in every slot, so the only
thing an author decides is *which slot*, which is the "who causes it" question
and nothing else.

`Changed` is the exception, and it failed silently until it was looked for.
"Changed since when?" needs a moment remembered, and only `until=` has one:
the instant before the act. Given no baseline it compared against `None` and
therefore held immediately — `ui.wait(Changed(node))` returned at once, and
`given=Changed(...)` was a gate that never gated. So `wait()` now takes its
own baseline (meaning "changed since the wait began", a question with an
answer) and `given=` refuses the value outright, naming what to say instead.
A condition that always holds is the worst failure available to this layer,
and this was one.

### A locator is a value, and the verbs take only that

Discussion #98's open question — "value-like enough to patch, Python enough to
stay honest" — settled by counting. In one real action the same selector was
written **four times**: the act, its postcondition, the dismissal and a read.
As keyword arguments spread through four calls, those are four places anything
repairing the action has to find and understand; as a value they are one, and
its `repr` is a Python literal — storable, diffable, replaceable without
parsing code. That is the line the first post drew, and a frozen dataclass
lands exactly on it: no grammar, no parser, no config format.

Three forms were on the table. Keyword arguments, which cannot be lifted out.
A value class. And a string expression, with `focus_path_pattern` as the
in-house precedent — rejected, for two reasons that outrank its compactness:
a path is *structural*, and resilience to a changed structure is the whole
point of the layer, so a notation that encourages structure-dependence works
against it; and #98's own anti-goal says keyword arguments are harder for a
generator to get wrong, while a string is the least checkable form there is —
a wrong keyword raises, a wrong string silently matches nothing. If a string
is ever wanted it arrives as `Locator.parse(...)`, an entrance rather than a
replacement.

**The verbs take the value and nothing else.** They are a high-level layer and
need not match `UINode.find`'s keyword style, which stays as it is: one
addresses an element for acting-with-retries, the other is a plain read.

**`within` is deliberately not in the value.** Scope is a live node, and a
value holding a handle cannot be written down, kept or compared. It stays an
argument of the call. `predicate` *is* in the value, and is the one field
nothing can patch — worth showing rather than hiding, so a reader can see
which part of a locator is opaque. And `node=` remains, because "the third tab
from the list the previous step enumerated" is not a locator and will not
become one: **what to wait for is data, what to act on is sometimes a handle.**

### What may be combined, and what is refused out loud

`locator` and `within` **compose**: the value says which element, the scope
says where to look for it. That is the pair the design is built on.

`node` **excludes both**, and says so rather than quietly outranking them.
Passing a node and a locator used to drop the locator in silence, which is
"the argument I wrote was ignored" — the same failure as a press that reports
success and does nothing, and it reads on screen as acting on a stale node
while the code plainly says otherwise. Same for `node` with `within`.

`Appears` had the same hole from the other end: a locator together with
`title` but no `app` fell through to "return the window", answering a question
about a button with a window. The rule is now one sentence — **with a locator
it is an element question, without one a window question** — and `app` /
`title` scope the search rather than replacing it.

`scroll` had a worse version of it, which was ambiguity rather than silence:
`within` meant *the view* with no locator and *where to look for the view*
with one. Documented as such, which does not make it better. It takes `node`
for the view in hand now, like every other verb, and `within` means one thing
everywhere.

### Which verbs exist, and the test they had to pass

`click`, `send_key`, `activate`, `fill`, `scroll`, `choose`. The test for
admission is not "an action does this often" but **does it have an act, and a
postcondition a caller would otherwise loop over**. Reading has no act, so
`find` stays a read. Scrolling *to click something* has an act but the
postcondition belongs to the click, so it lives inside the ladder rather than
in the vocabulary.

`scroll` is in the vocabulary anyway, for the case reading cannot serve at
all: **a virtualised list has no element for a row it has not drawn**, so no
locator finds it and no walk bound helps — the only way to read the fortieth
row is to bring it into view. Its hazard is the opposite of `click`'s: not
double-acting but scrolling *past*, so its `retry_interval` is short and it
looks between turns rather than after a page of them.

`fill` is the thin one, and knows it: `set_text` already focuses, verifies the
focus landed, writes and reads back. What the verb adds is the locator, the
precondition, and the one shape. It deliberately does **not** retry a
`FillFailed` — that means the write happened and the read-back disagreed, so
repeating it is the double-act hazard; a field that is not ready yet is a
`given=`.

`menu` is macOS-shaped and says so. There the menu bar is an OS-level part
readable in full *while closed*, so it finds the leaf in the closed tree and
presses that, opening nothing on the way — which is what `MenuItemsSource`
already relies on. Windows has no menu bar in that sense, and it raises naming
the fact rather than half-working.

It was called `choose` for a day, which was a naming failure worth recording:
the first reader took it for "pick an option out of a list" — a dropdown, a
combo box, a picker. That is a different verb, and a plausible one, but it is
**not in the vocabulary yet on purpose**: no action has asked for it. Every
verb here arrived because a real action needed it, and the one picker in the
one real action turned out to be a sidebar row, which is a plain `click`. **Deferred, not
forgotten**: when a picker does ask, the discussion reopens, and `choose` or
`pick` is the name waiting for it.

### One unqualified `interval`, and a word on every other one

`UI.wait(interval=)` is released and means the polling gap, so that settles
what a bare `interval` means: **how often to look**. Every other rate carries
a word saying which it is — `retry_interval` on the verbs, how long to watch
before acting *again*.

The pair was briefly `interval` and `retry_every`, which was unreadable from
the names alone: two different grammatical shapes, neither saying which layer
it belonged to. A shared suffix with a discriminating prefix is the fix, and
it leaves room — if looking ever needs exposing on a verb it arrives as
`interval` there too, beside the released name rather than against it.

Only `retry_interval` is a parameter today, because only acting again can be
got expensively wrong: too short, and a print dialog that takes three seconds
to open is opened three times. Looking is `wait_for`'s, whose default backs
off — quick to notice a fast answer, cheap when the answer is slow — and one
waiting policy for the whole codebase rather than a second one in `ui.py`.

### `given` exists because of the retry, not to save a line

`ui.wait(X); verb()` and `verb(given=X)` are **the same thing when there is no
`until`** — the implementation's `until is None` branch is literally wait-then-
act, and `given` there is sugar. With `until`, they are not the same: the
hoisted `ui.wait` guards only the first attempt, while `given` is re-checked
before every one. And a retry means time has passed and something moved, so
the moment a hoisted guard is least trustworthy is exactly the moment it is
used. Hoisting `given` out means hoisting the loop out with it, which is the
thing this layer removes.

Two smaller reasons, neither load-bearing: the failure message names the guard
*and* what it was guarding (`sending 'Cmd-P' never started: waited for the
front window…`), which matters under a premise of mechanical diagnosis; and
one call per step is one shape for a generator to get right rather than two.

### `Stable` is a `given`, never an `until` — and `Changed` is gone

Run `Stable` (the screen has stopped moving) through the same test and it
falls out. It is not something an act *produces* — it is the absence of change
— and it **is satisfied by the calm before the act's effect starts** as
readily as by the calm after. `until=Stable(...)` therefore has a race built
into its meaning. `given=Stable(...)` is coherent: too-early satisfaction just
means acting on a quiet screen, which was the point, and per-attempt
re-checking is right because the screen can start moving again between tries.

"Click, then wait for the dependent field to re-render" is then not the verb's
business at all — it is the *next* step's precondition, or a bare
`ui.wait(Stable(...))` before a read.

And the rule that generalises: where a state can be named, name it —
`Appears(text="page 2")`, `Reads(row, value=…)`. `Stable` is the escape for
what cannot be named, and an escape is easy to reach for, so it says so in its
own docstring.

`Changed` — the same escape for *state* rather than timing — **was taken out
of the public surface**, having been the thing that was wrong three times: it
is a difference-wait, which the authoring rule above exists to warn against;
it held immediately wherever no baseline was remembered, which was silent; and
its timing twin turned out to need refusing as a postcondition for a third
reason again. `Reads` says what `Changed` was reached for, and says it
correctly. The whole baseline mechanism went with it — nothing else needed a
remembered moment, and an abstraction kept for a future caller is one nobody
has specified.

`Stable` is refused as an `until` by the API rather than by documentation
(`Condition.postcondition`), and it cannot be asked at an instant at all: its
`check()` raises, because a single look cannot answer "has it been quiet".
It brings its own `wait()`, which is `wait_for_stable` — the one value whose
question is about a stretch of time, and the reason `Condition` has a `wait()`
at all.

## There is no Menu page on Windows

- **A menu bar is a macOS concept.** There it is an OS-level part: one per
  application, always at the top of the screen, always present, and readable
  in full *while it is closed*. That is what makes `MenuItemsSource` possible
  — every command in the application, flattened, without opening anything.
- Windows has none of those properties. A menu belongs to a window, sits at
  the top of it or nowhere at all, and is **populated when it opens**: an
  unopened `MenuItem` reports no children (measured, Notepad and tk alike).
  Reading the leaves would mean expanding each item, finding the popup (hosted
  outside the item, not under it), reading it and collapsing again — menus
  visibly flashing open, a cost per top-level item, and a modal menu loop in
  the target application while it happens. Attempting it against a tk window
  wedged the UIA call until the process was killed.
- So Keyhac does not offer a menu page there, and the shipped config builds
  the "Menus" page on macOS only. **Nothing is lost:** a menu's top-level
  items are UI elements of the window like any other, and
  `WindowControlsSource` already lists them (role `MenuItem`) — measured on a
  tk window: File, Edit, Shell, Debug, Options, Window, Help. Choosing one
  opens that menu, which is what clicking it does.
- The mechanism carrying the decision is `UIElement.menu_bar()` returning
  **None** on Windows. `MenuItemsSource` asks the platform whether there is a
  menu bar, and there the honest answer to that question is no — so the
  decision lives in the platform layer and `keyhac/core/` stays free of
  OS knowledge, rather than the source branching on the platform name.
- Discarded on the way: preferring MenuBar "Application" over the title-bar
  MenuBar "System" (a window with a menu bar has both, and the system one
  comes first in the tree, so searching for a bar found the wrong one). It
  worked, but it only bought a list of top-level names that Controls already
  had.

## Candidate pages

- **Two axes, and they are different questions.** A *page* is which set of
  sources the window is over; `@Name` is which of the sources on that page you
  meant. Conflating them is what the first two attempts did, and it is what
  made them confusing.
- **Left and Right move between pages.** Not a key shared with the query, so
  there is no second reading of what was typed and nothing to disclose. Three
  pages with the common one in the middle puts every page one keystroke away,
  which answers "how many more presses" by making the answer always one.
- **The window opens on the middle page**, not the first — otherwise the whole
  point of putting the common one in the middle is given away, since it would
  cost a press and one side of the row would be two away. It rounds *left* on
  an even count, which is what makes two pages open on the first: there is no
  middle of two, and the alternative reads as opening on the wrong one. Always
  the same page, whatever the last press left behind, or the key would mean
  different things on different presses.
- **They clamp, they do not wrap.** An edge that stops is what makes three
  pages a place you point at rather than a ring you count around, and "which
  way is shorter" is the question this arrangement retires.
- **The chevron goes where the pages stop.** An arrow at the last page offers
  a move that does not happen, and saying which end you are on is the row's
  job. It is blanked rather than removed: dropping the glyph narrows the
  widget, the field beside it grows into what it gave up, and the name jumps
  sideways every time you reach an edge. A row that moves as you page is worse
  than one with a gap in it. A click on the blank half is swallowed - paging
  would clamp anyway, but a click that visibly does nothing beats one that
  silently does nothing somewhere else.
- **Bare arrows only.** `Ctrl-Left` is a word, `Shift-Left` a selection and
  `Cmd-Left` the line start, and all three arrive under the same key name;
  taking them too would leave the field unable to do any of it. Bare Left and
  Right therefore left `_FIELD_KEYS`, and their modifier forms are let through
  beside it.
- **`@Name` narrows to one source, inside the current page.** It filters by
  the name the badge beside every row *already shows*, which is the whole
  reason it does not need explaining: the thing the sigil names is on screen
  before the sigil is typed. `@Action` on a page without that source empties
  the list, and the empty list explains itself.
- **A declaration, not an inference.** This is what the two rejected attempts
  got wrong. Completing a bare token on Tab meant the same text had two
  readings — a filter, which every keystroke displayed, and a page prefix,
  which nothing displayed — and Tab acted on the invisible one. Typing `act`
  to filter and landing in a different page is the symptom. A sigil cannot do
  that: the user typed it, so it is already on screen.
- **The old objection to a sigil no longer holds, and was half wrong anyway.**
  It was rejected because a typed prefix could not let the query survive the
  move, and because "with Migemo the query alphabet is exactly ASCII". The
  first is void — pages moved to the arrows, so nothing about `@` touches the
  query's survival. The second was overstated: the wildcard alphabet is `*`
  and `?`, and Migemo's input is romaji, so `@` is reserved by neither. What
  is true is narrower — `@` at the start of a token can be a thing someone
  wants to search for — and that collision is *visible*, unlike the one it
  replaced.
- **A lone `@` narrows to nothing and is not searched for.** Treating it as
  text empties the list for one keystroke, which reads as "no results" at
  exactly the moment the user is starting to say which source they mean.
- **`@` stays in the field as ordinary text**, rather than becoming a chip:
  Backspace then edits it like anything else, and nothing has to be built to
  draw it.
- **Tab lengthens the `@` token and opens no list.** The names are on screen
  already, and the chooser's only list is the rows — borrowing it to show
  sources would cover the badges that are the answer. So Tab commits nothing,
  opens no mode, and has nothing to dismiss; where it cannot lengthen, the
  badges are the list. It does nothing at all to a bare word, which is the
  surprise it replaced.
- **`source_of` is not `badge_of`.** With one source the badge slot belongs to
  the source itself — the menu source puts a keyboard shortcut there — so the
  two questions have different answers, and only one of them is always a
  source's name.
- **Three pages is the recommendation, and `@` is what makes it enough.** The
  config shipped eight, and it shipped eight because a page was the only way
  to narrow to one source. Give `@` that job and the pages collapse to three:
  Run, Paste, Click. More than three is a key of your own bound to another
  `ShowCandidates` — a key is the scarce thing, but it is yours to spend.
- **A page is a verb, the query is the noun, `@` is which of the things there
  you meant.** That is what picked those three words. The first names were Do,
  Paste, Screen — two verbs and a place, because page 3's rows share no single
  verb (a menu item is invoked, a control pressed, a window raised), and
  "Screen" was the only word covering all three. But the query *carries across
  pages*, and naming them for what Enter does is what gives that carrying a
  meaning: type `mail`, and Left/Right asks run it, paste it, click it. Under
  place-names the same gesture only says "look somewhere else". "Do" also
  excluded nothing — every row in the window does something — and sat directly
  above its own near-synonym, the `Action` badge. The one thing paid for is
  `OpenWindows` on the Click page: raising a window is the weakest fit of the
  three, and worth it. Both sources already describe themselves in the word —
  `WindowControlsSource` is "everything you could click in the front window",
  and `MenuItemsSource` ends "with everything else clickable".
- **`ChooserPage`, not `Scope`.** Renamed while it was free: `Scope` had never
  shipped (v2.2.3 predates the candidate window), and once `@` does the
  narrowing, "scope" actively misleads — it sounds like a filter. Long name
  for the same reason `CandidateSource` has one: `keyhac import *` is flat.

## The key-bindings source

- **The one source nothing outside Keyhac can offer.** macOS 26's Spotlight now
  does menu commands and clipboard history natively, so those two sources are
  where Keyhac competes worst on that OS; this one it cannot compete with at
  all, because the data is the engine's own.
- That comparison is **macOS-only, and half the audience is not on it.** Windows
  has no Spotlight, so the menu and clipboard sources are unambiguously worth
  having there — "Apple already does it" is a reason not to *out-engineer*
  Apple at ranking clipboard entries, not a reason to leave a Windows user
  without the feature. The same config runs on both.
- It reads `Keymap._effective_keytable()` — *the table the hook resolves
  against*, not a re-derivation. Answering "what can I press here" by walking
  the configuration again would be a second implementation of the
  merge-in-definition-order rule, and the two would drift. It also means the
  armed multi-stroke table is what shows when one is armed, which is the right
  answer to the question.
- The cheap one, too: no traversal, no other process, just a dict the engine
  keeps current. Contrast the menu source's 84–298 ms.
- **Multi-stroke prefixes are expanded to their leaves**, the same idiom the
  menu source uses for submenus: `Fn-X › A` is the sequence you would type,
  and those are exactly the bindings nobody remembers. The prefix itself is
  not a row — it is not a command.
- `D-` is stripped from a key expression because almost everything in the list
  is a key down; `U-` and `O-` stay, because those *are* the unusual thing
  about the binding.
- **Choosing a row runs it**, which is the point rather than a bonus: a
  binding you can run from a list does not need a key of its own, and running
  out of keys is what this whole window exists to fix.

## Making a slow source feel fast

- Measured first, and it moved the target: the first control is on screen in
  **16 ms and the thirtieth in 39**, out of ~370 for the lot. Raw speed was
  not the problem by then; not being able to tell an unfinished list from a
  finished one was. A query that has not matched *yet* reads as one that never
  will.
- So the search row carried a **"… n" note while a source was still
  producing** — no milliseconds saved, but the difference between "there is
  nothing" and "not yet". **It has since been removed**: the walk moved to a
  worker and a fill went from ~11.7 s to ~0.25 s, and a note describing a
  state nobody is left looking at is a thing appearing and vanishing beside
  the query for no reason. The reasoning was right for the speed it was
  written at; the speed changed. See "Streaming a source".
- **Breadth-first was tried and rejected.** It reaches the first rows sooner
  (3 ms against 16) and is worse at everything else: within the same node
  budget it found 96 controls against 152, because breadth spends the budget
  on wide shallow layers and never reaches the deep ones — and its first rows
  were status-bar noise where depth-first gives the toolbar.
- **A source is read once per window — keyed on the source object, not on the
  page.** Tabbing between pages used to re-walk, and keying on the page
  would still have walked the same menu bar twice for a `MenuItemsSource` that
  sits both in an everything-page and in a page of its own. Sharing the
  instance is how a config says "this is the same source"; building two says
  they are two, which is the right answer when they differ — two
  `SnippetsSource` with different snippets are not interchangeable.
- A **half-read source keeps its generator**, and a row read for one page
  lands in the source's own list as well as the window's, so a different page
  sharing it starts from where the first got to rather than from nothing.
- What makes keeping any of it safe is not a judgement about staleness: the
  dismissal watch closes the window the moment the front window changes, so
  nothing a source read can have gone stale while the window is up.
- The cache is the **window's, not the process's**. A reopened window is a new
  question about a screen that has had time to move.
- Background prefetching is available after all, and was not while this was
  written. It was ruled out on a rule one level too broad: the contract in
  `platform/base.py` says AX **into our own process** off the main thread
  crashes with SIGTRAP, and that had been read as "accessibility calls must
  stay on the main thread". The sources that are slow read *other* processes
  by definition. See "Streaming a source" below for what was measured. What is
  still true is the other half of the objection: walking on every focus change
  spends the cost for windows the user never asks about, so prefetching is a
  question about *when*, not about whether it is possible.

## Ranking a merged list

- **A hit has a quality, not only a yes.** Concatenating sources buries the
  small ones: a thousand clipboard entries in front of every menu command, and
  typing `save` listing every clipboard entry containing "save" before
  `File › Save`. `Match.rank(text)` is the sort key, lower first.
- **A tuple, not a number.** Weighing "starts with" against "is shorter" as
  floats means inventing constants nobody can defend; ordered fields say the
  same thing without them — bucket, then position, then length. Buckets: 0 the
  text starts with the match, 1 the match starts a word, 2 it is inside a word,
  3 it hit but cannot say where.
- **Derived from `spans()`**, so a matcher earns ranking by being able to
  localise its hit and needs no separate implementation. The empty query ranks
  everything equal, so an unfiltered window keeps the order its sources
  produced — clipboard history newest first.
- **Sorted stably**, so rows the query cannot tell apart keep source order.
- **Ranking and "appending never reorders" only appear to conflict.** What is
  held still is the *candidate*, not its index: it is found again wherever the
  new order puts it. And the window in which rows arrive is exactly the window
  in which nothing is selected — the list proposes no row while the filter
  field holds the focus — so during streaming there is usually nothing to
  hold still at all.
- `set_items` drops the viewport, so `_append` restores the offset *before*
  moving the selection. The other order leaves the selection off-screen
  whenever ranking moved it.
- The compiled `Match` is **kept on the window**. Recompiling per arriving
  slice would pay Migemo's whole cost — the regex build — dozens of times
  while one source streams.

## Streaming a source

- A source may **yield** instead of returning a list. The window drains the
  generator as it goes, so its first rows are on screen while it is still
  finding the rest.
- **Where it is drained is the source's own declaration**, `background`. False
  by default, which keeps a generator on the main thread in 2 ms slices —
  right for anything touching the UI or the keymap, and the only safe default
  for a source someone else wrote. The accessibility sources set it True.
- **The main-thread path is slow in a way that is not the walk's fault.** The
  drain rides puikit's animation tick, and a tick callback with no animation
  behind it runs at the *idle* rate — measured on the real backend, 10.0 Hz.
  So a 2 ms slice every 100 ms is a 2% duty cycle, and the cost of a source is
  not what it reads but `work / 2 ms × 100 ms`. Measured end to end, Chrome's
  menu bar: **11.7 s** to fill. This is why the earlier note here — "first row
  at 16 ms, all 89 over 344 ms" — did not match live use: it timed the
  generator, not the delivery.
- **A worker simply runs**, so the fill costs what the walk costs. Same window,
  same source, real backend: Chrome's menus **11,723 ms → 257 ms**, VS Code
  4,724 → 213, iTerm2 7,420 → 311, Chrome's controls 9,544 → 342. First row
  halves too (130 ms → ~60), because nothing waits for the first tick.
- **What makes the worker safe was measured, not assumed.** An AX read into
  another process releases the GIL while it waits: against a deliberately
  frozen application, a call sat in the worker for 1.51 s (returning
  `kAXErrorCannotComplete` on AX's own ~1.5 s messaging timeout) while the main
  thread's Python throughput did not move — 4.91M vs 5.0M iterations per half
  second. The contention also runs the right way round: a main thread busy with
  Python starves the worker (149 AX calls/s against 24,400), not the reverse,
  so a keystroke never queues behind the walk. The cost to a hook-sized piece
  of main-thread work, with the walk running flat out, is 0.19 ms median
  against 0.06 idle.
- **One worker, not several.** Six applications walked on six threads took
  948 ms against 935 ms for the same six in a row — 1.0×. The cost is the
  PyObjC marshalling in *our* process, not the wait in the other one, so the
  GIL is the ceiling and more threads only divide it. It also means the only
  way to make a walk itself faster is to ask fewer times — which is what the
  menu walk's batched read does.
- **`candidates()` is always called on the main thread**, whatever `background`
  says; only the generator it returns moves. That is where a source resolves
  what it needs from the UI — which application is frontmost, which window —
  and `WindowControlsSource` was reshaped from a generator into a function
  returning one so that its `get_active_window()` stays there.
- **Delivered in batches**, 64 rows or 30 ms, whichever comes first. Per row
  would pay `_append`'s re-rank and redraw once per row; per completion would
  give up the streaming the whole shape exists for.
- **Nothing announces the filling any more.** The "… n" note earned its place
  against an 11.7 s fill; against a quarter of a second it describes a state
  the user never sees, and appears and vanishes beside the query to do it.
  Removed with the slowness that justified it.
- **Two streams, not one.** `_collect` splits the unfinished sources by
  `background` and hands the window two generators. Merging them would put
  every row of both on whichever thread drained first.
- **A still backend drains inline.** `MemoryBackend` has no
  `call_on_main_thread` — the base raises — so there is nowhere for a worker to
  land rows. The tick drain already had this shape for the same reason.
- **Time-boxed, not counted** (the main-thread path). An accessibility call's
  cost varies by orders of magnitude between a menu item and a node inside a
  web area, so "twenty rows per tick" is a different amount of frozen keyboard
  every time and "two milliseconds" is not.
- **A list source does not stream at all.** There is nothing to gain by
  deferring rows already in hand and much to lose in making every caller wait
  for them, so `ChooserAction._collect` splits at the source level: lists go
  straight into the window, generators are left for it to drain.
- **Appending never reorders.** Rows already passing the filter keep their
  indices, so the selection and scroll position carry over — unlike a changed
  query, which resets both deliberately. Without that asymmetry a list that is
  still filling moves under the hand choosing from it. Ported from XeFM's
  `add_items`, which is the one part of its shape that transfers unchanged.
- **Abandoning is dropping the iterator.** A page switch or a close simply
  stops pulling; nothing has to be told to stop, and there is no thread to
  join. The cancellation question discussion #112 raises for the iterator
  interface answers itself once the producer is a generator.
- Opening a window **registers** the drain, it does not run it. Tests turn the
  handle themselves (`MemoryBackend.run_animation_ticks`), which is also what
  proves the rows arrive through the pump rather than from the constructor.

## The actions source

- **Listing does not import**, which is the whole reason this can exist:
  `keyhac/mcp/extensions.py`'s AST scan reads a file without executing it, so
  a module no `config.py` imports stays inert on disk and a class runs at one
  moment — when the operator picks it. Auto-registration via
  `__init_subclass__` was considered and cannot work here: registration
  happens at class-definition time, so it would see exactly the actions
  already bound to a key (which `KeyBindingsSource` already lists) and miss
  every unbound one, unless every half-written file were imported to
  enumerate it.
- **`ThreadedAction` subclasses only** — not every callable class. A class
  defining `__call__` binds to a key perfectly well and is deliberately not
  offered: the main thread services the keyboard hook *and* every PuiKit
  window, so a list whose rows might block it is a list that can freeze the
  keyboard. The vocabulary makes this confusing (there is no `Action` class,
  and "action" is otherwise a role) — recorded in
  [next-major.md](next-major.md).
- **One needing constructor arguments is listed and says so**, rather than
  hidden. An action missing from the list reads as Keyhac not seeing the file,
  which is a much worse thing to debug than a row that explains itself.
- It is the other side of `KeyBindingsSource`: one asks what the keys do, this
  asks what there is to run.

## A chosen row carries no arguments (issue #120)

The candidate window is one thing: pick a row, it happens. Choosing a row does
not supply a value to whatever the row runs, and this is a decision rather than
a gap.

- **Constructor arguments are for authoring.** The authoring skill passes them
  through `start_action` to dry-run an action while implementing it, for example
  `{"limit": 1}` (#256). A chooser does not use them: the Run page starts an
  action with its defaults, and keeps refusing a class with required arguments
  with a message saying to give them defaults.
- **An action that needs a value typed by hand asks for it itself**, by an
  explicit public API call that shows a dialog. Keyhac does not notice a missing
  argument and resolve it automatically. The dialog should be designed for what
  the action's developer intends, and a bare list of arguments carries too
  little information to give the best UX.
- **No such dialog API exists yet.** It gets designed when an action needs it.
  It cannot avoid the question that kept a second candidate window out of
  discussion #112: waiting for an answer means blocking, which touches the
  Action execution model and the meaning of cancellation.
- **Rejected as chooser features:** a second window for choosing the argument,
  and a typed tail (`deploy staging`), where the same characters cannot both
  narrow the list and be the argument without a separator. A source can still
  make one row per value, and a binding can still fix a value
  (`kt["F5"] = Deploy(target="staging")`).

## The window-controls source

- Discussion #112's original target, and the reason the window had to stop
  taking the keyboard focus at all: a list of "what is actionable here" that
  changes what is actionable by opening is no use to anybody.
- **It streams because there is no cheap version.** Measured: a heavy
  application's tree is 3000 nodes and 460 ms, `roles=` does not reduce that
  (495 ms — the walk is the cost, filtering only changes what is reported),
  and depth trades everything away (VS Code yields 4 controls at depth 6
  against 117 at depth 40). So the walk yields, and the first controls appear
  in ~16 ms while the rest arrive over the rest of it.
- **Where the time actually goes**, over VS Code's 4000 nodes:

  | | ms |
  |---|---|
  | `AXChildren` traversal alone — the floor | 224 |
  | + one `AXRole` read per node | 332 |
  | + `describe()` on every node | 587 |

  So the walk reads the **role first** and describes only the elements the
  role says are worth reporting — 376 ms live, against 590 before, for the
  same 157 controls. `describe()` is a batched read of nine attributes and
  most of a window is groups and static text, so describing everything paid
  eight reads per node to learn one thing.
- What is left is **~150 ms above the traversal floor**, and closing it would
  mean asking for the role and the children in *one* batched call instead of
  two — a new platform primitive, for a third of what is already spent.
  `AXVisibleChildren` was tried as a cheaper traversal and is not one: the
  window answers it with nothing.
- **The `seen` set is load-bearing, not cycle paranoia.** A table's cells are
  children of their row *and* of their column, so without it every cell of
  every table is reported twice — the same finding `uitree.py` records.
  Windows returns no identity (its control view is a real tree), and two
  distinct controls must not collapse into one, so "no key" means "do not
  dedupe" rather than "the same".
- **Only named controls are offered.** An icon-only button with no label, no
  description and no tooltip cannot be typed for, so listing it adds a row
  nobody can reach. The overlay view is where those become reachable, by
  label rather than by name — which is the argument the discussion makes for
  keeping a label path alongside filtering.
- **This is what `provenance` was for, and the numbers justify it.** Of VS
  Code's 131 controls, **113 are named only by `AXDescription` and 18 by a
  real title**; Claude's 134 split 80/53/1. Without the name fallback chain
  the source would list 18 controls instead of 131. Recording *which*
  attribute answered matters because it decides what else can find the
  element: one reachable only through its tooltip cannot be found by
  `find(name=...)` in an action either.
- **The chain is not worth widening, measured.** A status-bar control reading
  `UTF-8` whose tooltip says *Select Encoding* is the obvious argument for
  preferring the tooltip, or for searching both. Neither survives the data.
  That particular tooltip is **not in the accessibility tree at all** — the
  button carries `AXDescription = "UTF-8"` and an empty `AXHelp`; VS Code
  draws its own, so nothing reachable holds the better name. And across every
  running application, the controls whose names *do* disagree fall into three
  shapes and none of them is a better name: identical text, one a truncation
  or continuation of the other (`Copy code` against `Copy code to clipboard`),
  or boilerplate that belongs to the page rather than the control — GitHub
  puts *"This path skips through empty directories"* on a path segment, and
  making it searchable would match that link on a query about empty
  directories. In a ranked merged list a false positive costs more than a
  missing alternative name. The sample is Chromium-heavy, which is not an
  accident: there `AXHelp` is the HTML `title` attribute, so duplication and
  boilerplate are what it is *for*.
- A `help`-derived name is the weakest of the three and it shows — macOS's
  window zoom button lists as *"this button also has an action to zoom"*,
  which is a tooltip sentence rather than a label. Kept, because a bad name
  beats no row, and `provenance` is what a future view can weigh it by.
- **`rect` is exercised for the first time here**, on every row. It is what
  the overlay view will draw against.

## The menu-items source

- **Measured before it was designed.** Walking a window's whole accessibility
  tree costs 460 ms on VS Code and is still truncated at 3000 nodes, of which
  only 303 have a name; `roles=` does *not* help (495 ms — the walk is the
  cost, and filtering only changes what is reported), nor does pruning content
  subtrees (433 ms). Depth is the only lever, and at depth 6 VS Code yields 4
  elements instead of 117. There is no cheap way to enumerate a heavy app's
  controls. The menu bar, by contrast, is bounded and almost entirely named:
  77–202 items in 84–298 ms. That is why menus came first.
- **It belongs in a `ChooserPage` of its own** for the same reason — a merged page
  opened on every keystroke cannot afford a quarter of a second.
- Only **leaves** are offered. A row that merely opens another menu is not a
  command, and a list of those would be a worse menu bar rather than a better
  one. Disabled items are skipped; "cannot tell" counts as enabled, so a
  platform that does not answer never silently empties the list.
- **The modifier mask was read off real menus, not a header**, because two
  bits are not what one would guess: `0x08` *clears* the otherwise implicit
  Command, and `0x10` is Fn. Terminal's Split Pane (Cmd-D) reports 0, Show
  Next Tab (Ctrl-Tab) reports `0x08|0x04`, Fill (Fn-Ctrl-F) reports 28.
- A key with no character — Home, Page Up, Tab — reports a private-use glyph
  that prints as a box, and also a **virtual key code**, which goes through
  Keyhac's own name table. The shortcut then reads in exactly the spelling a
  config would write.
- **A lone source owns the badge slot.** With several sources the window shows
  which one a row came from, because that is what a mixed list hides; with one
  there is no such question and the source annotates its own rows — the menu
  source puts the shortcut there, so picking a command twice teaches the key
  the third time.
- **Read from the active window, not from `keymap.focus`** — the same trap
  that made the dismissal watch close on a click. A `Focus` mixes its sources:
  its pid is the frontmost application, which the popup never becomes, while
  its window title and element come from the *AX-focused* application, which
  the popup **does** become. Reading the menu bar from there gets Keyhac's,
  and Keyhac is an accessory app with no menu bar — so the page came up
  empty. `get_active_window()` reads the frontmost application throughout.
- Worth knowing: **a custom-drawn application exposes almost nothing.** XeFM,
  a PuiKit app, offers 4 elements and 7 nodes — and Keyhac's own windows are
  the same. This source is for other people's applications.

## Migemo

- Engine: oguna's `pymigemo` — pure Python, BSD-3, dictionary bundled in the wheel.
  **Not a hard dependency**: absent, `keyhac/core/migemo.py` degrades and the default
  matcher is exactly `SubstringMatcher`.
- **Union, never replace.** Migemo is added on top of the caller's own matching, so
  an engine quirk can only ever *add* matches. XeFM reached this rule the hard way;
  a hard dependency would invert it and let a pymigemo bug remove matches.
- **The minimum-length gate is load-bearing.** Generating the regex costs ~1.4 s for
  a 1-character query and ~0.5 ms for seven (measured, Apple silicon). A filter field
  recompiles on every keystroke, so without the gate the window freezes on the first
  character.
- **The LP64 runtime patch.** pymigemo 0.0.1 reads a 32-bit dictionary field as
  `array('L')`, which is 8 bytes on macOS/Linux; `_Array32` swaps the binding before
  the engine is built. Inert on Windows and once upstream lands its own fix. Pin the
  version — the patch reaches into internals.
- **The romaji-table patch.** pymigemo's romaji lookup can never hit its table's last
  key (`zu`), so every word spelled with ず went unfound (issue #367), and one key
  (`~`) sits out of sorted order. `_repair_romaji_table` re-sorts the table in place
  and appends a sentinel key, so no real key is last.
- **Wildcards bypass Migemo.** A generated regex would collide with `*`/`?`, so a
  query using them keeps exactly the wildcard semantics it asked for.

## Console

- `LogView` ring buffer with per-level colors, log-level dropdown, hook on/off toggle
  (with AX permission recheck on macOS), last-key + focus-path inspector fields with
  copy buttons. Log text at 11pt, one below the 12pt UI font.
- `print()` and `getLogger` both land here; stdout/stderr are redirected into the
  console ring buffer.
- Closing hides; visibility persists in `settings.json` (polled from the console's
  health tick — PuiKit has no visibility-change callback).

## Balloon

- **A screen mark, not a window** (PuiKit `mark_screen`). It was a frameless
  topmost non-activating window with a `Label` in it — five window-style fields
  spelling out "a tooltip" — and it could be *clicked*, which for a tooltip is
  simply wrong. A mark says the intent once, comes with click-through, and
  schedules its own timeout.
- The old window sized itself with `min(70, max(14, len(text) + 4))`. That was
  a wrap width with no name, and no way for a long balloon to do anything but
  be cut short; it is `max_width` now and the text wraps.
- **Placement lives in `pop`, not in the caller** (issue #152). It first lived
  in the multi-stroke callback, which is the one balloon Keyhac pops for
  itself — so `keymap.pop_balloon(...)` from a config had no anchor and went
  to the corner, on a multi-monitor setup a screen the user was not looking
  at. keyhac-win resolved the caret inside `popBalloon` itself, and for a
  reason that is not about tidiness: a balloon answers a keystroke, so where
  the keystroke was typed is not a policy any individual caller should be
  choosing. `anchor=` names the exceptions — `"window"` for a balloon about
  the window rather than a place in it (the chooser's unreachable-row report),
  and `"corner"` for a balloon that is not about a place at all, which is the
  one placement that asks the platform nothing. None of them makes `pop`
  callable off the main thread — the mark is a window, and that was always
  main-thread work. An explicit `near=`/`over=` still wins, which is what
  `ReportCaretAnchor` passes: it has just reported an anchor, and a second
  read could answer differently.
- Placement: under the caret when one can be read and believed, and otherwise
  the top-right of the main screen's work area, at the widest the mark could be
  rather than at its actual left edge — a mark sized to its text does not know
  that edge until it exists, and this keeps a short balloon a little further in
  rather than letting a long one run off.
- **The caret, then the focused control if it is small enough to be a place,
  then the focused window's title bar, then a corner.** The title-bar step is
  what Excel needed: with no cell being edited its grid has no caret and is
  far too tall to be a place, and a balloon in a screen corner for a window
  in front of you is a balloon somewhere else entirely. The top edge of a
  window, centred, is a strip that holds nothing anyone is reading, it names
  the window the balloon is about, and it is where the work is. The corner is
  left for having no window either.
- **Why the control step exists at all.** "A control is not a better corner,
  it is a worse caret" was the first rule here, and the measurement overturned
  half of it: under a one-line field is within a line of where the caret is.
  It is only a *tall* element that is neither where you are looking nor out of
  the way, so it is refused by height (`_MAX_PLACE_HEIGHT`) rather than by
  category. Without that step every Electron application is a corner forever —
  see below.
- The size it flips and clamps with is an **estimate**, and has to be: the
  mark sizes itself to its text and does not exist yet. Being wrong by a line
  moves the balloon by a line. The chooser has no such problem, its window
  knowing its own frame before it is shown.
- **The estimated width is the text's, not the wrap width.** The corner
  placement uses the widest the mark could be, deliberately — it is being
  pushed against the right edge of the screen, and a short balloon then sits a
  little further in rather than a long one running off. At a caret that same
  number is a bug: measured with Terminal.app near the right edge of a
  1710-wide screen, a caret at x=1406 and an eighteen-character balloon
  measured as seventy columns decided it would not fit and clamped to
  1710 − 560 = 1150, a quarter of the screen left of the caret it was meant to
  be under.
- **The focus is asked for when a balloon opens, not taken from
  `keymap.focus`.** The snapshot was the free answer — refreshed at the top
  of `_on_key_down`, so it belongs to the very keystroke that armed the
  prefix, and reading it keeps a second focus lookup off the hook's clock.
  On macOS it is also true: that provider reads `AXFocusedUIElement` fresh
  every time. On Windows it is a cache keyed on (foreground window, focused
  child window, title), because a full UIA walk measures 33 ms and cannot run
  on every key — and none of those three change when the focus moves *inside*
  a window. In a Chromium or Electron window they cannot: the whole UI is one
  HWND, so tabbing from the address bar into the page changes nothing the
  probe can see, and the balloon opened at the field the user had just left.
  Issue #44 is the same staleness found in the action API, where
  `keymap.ui.focused()` stopped reading the snapshot for the same reason.
  `get_focused_element()` measures 2.1 ms against a cross-process Edit, paid
  once per balloon rather than once per key, against a 300 ms hook deadline. The snapshot stays as the fall-back: it holds the window, and
  then the application, where the provider would rather say nothing. The
  chooser never had the problem — it reads the caret one turn of the loop
  later, where nothing is on the hook's deadline.
- Used for multi-stroke help (restores a keyhac-mac FIXME) and macro record
  state.

## Notifications have no level (issue #255)

`keymap.notify(title, text="")` has no INFO/WARN/ERROR argument, because the two
OSes have no shared way to show one. A config marks a level in the title, such as
`"⚠️ Backup failed"`, which reads the same on both.

What each OS offers, from its documentation and mostly not yet tried:

| | Showing a level | Other controls |
|---|---|---|
| **Windows** | `NIIF_INFO`, `NIIF_WARNING` or `NIIF_ERROR` in `dwInfoFlags` selects an icon. Windows 11 shows `NIIF_INFO` as a large icon in the notification; the other two are unchecked | None |
| **macOS** | None. The icon is always the application's | Sound, `interruptionLevel`, an attached image |

- On macOS, `timeSensitive` and `critical` need an entitlement, and `critical` also
  needs Apple's approval, so neither is a practical way to show a level. An attached
  image needs a file and shows only as a small attachment.
- A shared `level=` could therefore end up as nothing more than a sound on macOS.
- PuiKit's `post_notification` sends `NIIF_INFO` on Windows and sets no sound or
  interruption level on macOS.

A keyword argument can be added later without breaking anything, so nothing is lost
by waiting for a real need. The smallest useful form would be a sound on ERROR on
macOS and the matching icon on Windows. It needs a matching argument on
`post_notification` in PuiKit.

## Where a popup opens (issue #118)

- **A successful call is not a true answer.** Both OSes offer the caret —
  macOS `AXBoundsForRange` over `AXSelectedTextRange`, Windows
  `GetBoundingRectangles` over the TextPattern selection — and applications
  answer wrongly without failing. Measured in VS Code: the caret comes back as
  `(0, 1112, 0, 0)` for a text area whose own frame is
  `(1275, 981, 409, 40)`. No height, x at the screen edge, y outside the
  element entirely. A popup placed there is *worse* than the window centre it
  replaced, and nothing in the return value says so.
- **That answer is CGRectZero, flipped.** The y is the screen's height on
  every reading, whatever the element — which is Cocoa's origin converted to
  the top-left space. Electron is not reporting a wrong caret; it is reporting
  no rectangle at all through an API that has no way to say so. Asking the
  application to build its accessibility tree first
  (`set_manual_accessibility`, which exists for exactly this class of
  Chromium problem) changes nothing: measured before and after, identical.
- **The marker API answers where `AXBoundsForRange` does not.** Chromium and
  WebKit carry a second text interface keyed on opaque markers, and in a
  Gmail compose body — 24 characters of real text, `AXBoundsForRange` dead to
  both spellings and `AXLineForIndex` with it —
  `AXBoundsForTextMarkerRange` over `AXSelectedTextMarkerRange` answers
  `(142, 413, 0, 14)` for an element at `(107, 341, 512, 295)`. Zero width,
  one line tall, inside its element: a caret. So it is the last road tried,
  and it is tried only after the first has failed, being two more
  cross-process round trips.
- **A rectangle the size of its own element is not a caret**, and two
  unrelated roads answer that way — both of them a way of saying "nothing"
  through an API with no way to say it:
  - `AXBoundsForRange` in **Excel**, with no cell being edited. The grid is
    an `AXLayoutArea` of no characters, and every spelling — the character,
    the insertion point, even the caret's line — comes back as
    `(482, 293, 945, 624)`, which is the grid.
  - the **marker API** for an empty range. VS Code's editor is that case:
    Monaco's input proxy carries no text, so the selection covers nothing and
    the bounds of nothing are the whole element.

  Believing either is worse than having no caret at all, because a caret
  bypasses the height limit that keeps a popup from opening under a document
  — and a grid and an editor are exactly what that limit is for. The rule is
  `usable_caret`'s, not any platform's: it was written once in the macOS
  marker read and Excel walked straight past it through the other road, which
  is what a rule in the wrong layer does.
- **A newline is not drawn where the caret is** — the Windows half of the
  same character macOS meets from the other side. Measured in the Claude Code
  chat input inside VS Code, empty, caret at the start of it:

      the selection's text                : ''
      its first bounding rectangle        : None
      expanded to its character, that is  : '\n'
      its first bounding rectangle        : (3316, 1803, 32, 32)
      the caret's line                    : 'Queue another message…'
      the line's rectangle                : (2156, 1805, 276, 32)

  The degenerate range answers nothing, so the read expands to the character
  at the caret — and that character is a newline, whose rectangle Chromium
  draws at the end of the *line box*, which in a field 1240 wide is the far
  right of it. The balloon opened five hundred points right of the caret, in
  an empty box. macOS asks for the character *before* the caret and reads a
  newline as "the caret is at the start of the line below"; the Windows
  expansion runs forward instead, where a newline means only that there is
  nothing at the caret to bound. So it is refused, and the field — one line
  tall, and a place — is what the balloon opens under.
- **An element of no size is not something to check a caret against.**
  Measured in VS Code on Windows, which is the same editor answering the
  opposite way round: the focused element is Monaco's input proxy and UIA
  reports its frame as `(0, 0, 0, 0)` — what an element moved off screen
  answers — while the TextPattern selection over it is a *true* caret,
  `(900, 1116, 1, 32)` on a 200% display. Checking that caret against a
  rectangle at the origin rejected it for being nowhere near an element that
  is nowhere, and the balloon went to the title bar with a perfectly good
  caret in hand. An empty frame is the same answer as no frame at all: there
  is nothing to check against, so the caret is taken on trust, exactly as it
  is when `get_rect()` returns nothing.
- **Which is why the element fall-through gets the y right and the x wrong.**
  Monaco moves that proxy to the caret's *line*, so it is on screen where the
  caret is vertically — it has to be, or an IME would put its candidate
  window in the wrong place — but it spans the line rather than sitting at the
  caret's column. So a popup under it opens on the right line at the line's
  left edge. That is the ceiling for Electron, not a bug to be found later:
  the caret's x is not in the accessibility tree at all.
- **Native AppKit does implement it.** Measured against XeFM:
  `AXBoundsForRange(0, 1)` on a static text at `(88, 47, 40, 16)` answers
  `(88, 47, 8.8, 16)` — inside the element, one character wide, the line's
  height. So the mechanism is sound and the split is per-toolkit: native
  answers, Chromium/Electron does not, and the size fall-through above is
  what keeps the second half usable.
- So a reported caret is checked against the element it is supposed to be
  inside, and one that fails is no caret. That rule is `usable_caret` in
  `desktop_io/anchor.py` rather than in either platform, because the two
  platforms must not disagree about it and because it has to be testable
  without an application to be wrong.
- A caret has **no width and that is ordinary** — it is a line. Requiring
  width would reject every honest answer and keep the dishonest ones, whose
  distinguishing feature is missing *height*.
- **Past the last character, ask the one before it.** There is no character
  at the caret to bound then, and the insertion point is TextEdit's weakest
  answer. The character before the caret has bounds, and the caret is at its
  trailing edge — except after a *newline*, where the caret is at the start of
  the line below and nothing else in the AX vocabulary says so. Measured at
  the end of a TextEdit document: the insertion point gives
  `(101, 497, 0, 14)`, the newline at offset 62 gives `(101, 497, 576, 14)`,
  the caret's line agrees with both of them — and the caret is at
  `(101, 511)`. The balloon covered the line being typed on, and only ever on
  the last one, which is what a document ending in a newline makes of every
  other answer.
- **Ask twice: the insertion point, then the character at it.** Applications
  disagree about which spelling they answer, and the disagreement is not
  along any line you could guess. Terminal.app refuses the zero-length range
  (CGRectZero) and answers `(378, 1)` with `(524, 619, 756, 15)`; TextEdit
  answers the zero-length one and has nothing at `(44, 1)`, the caret being
  past its last character. Neither spelling alone reaches both. The second's
  width is whatever that character occupies — a newline runs to the end of
  the line, hence 756 — which costs nothing: placement uses the left edge and
  the height. Windows has the same split, a degenerate `TextRange` being
  allowed to have no bounding rectangles at all, and the same answer:
  `ExpandToEnclosingUnit(Character)` and ask again.
- The chain is caret → focused control → window centre, each falling through
  when it cannot be read *or cannot be believed*, so every failure ends at the
  behaviour issue #4 shipped rather than at nothing. `anchor="window"` opts a
  chooser out at the top: a window switcher has no business opening beside
  your caret.
- Placement is **below, left edges aligned**, flipped above when there is no
  room and clamped to the screen — what an IME does with its candidate window,
  and for the caret's own reason: the text being typed has to stay visible.
  Centring on a caret would put half the popup over what was just typed.
- **Below a caret in a field means below the field.** A caret is the text; a
  field is the text plus its padding and its border, and they do not end in
  the same place. Measured in Finder's search field: the caret is
  `(924.5, 202, 0, 16)` inside a field at `(891, 207, 242, 38)` — it starts
  five points *above* the field and ends twenty-seven above its bottom, so a
  popup under the caret opened inside the box it had been typed into. The
  caret's height is extended to the field's bottom edge; its **x is left
  alone**, the column being the one thing the field cannot say and the reason
  to read a caret at all. Only for a field — under a document's bottom edge
  is nowhere near the caret, which is what `_is_place` is for.
- **Every limit here is written in logical units, and Windows answers in
  pixels.** Keyhac is per-monitor DPI aware before its first window exists, so
  UIA reports physical pixels: on a 200% display every rectangle arrives twice
  the size it is described at, while `_MAX_PLACE_HEIGHT` counts lines of text
  and the caret slack counts points. Measured in Chrome's New Tab on one: the
  Google search field, one line high, is `(1180, 1086, 1179, 112)` — refused
  as a place, and the balloon went to the title bar of the window whose search
  box the user was typing in. macOS never showed it, AX being in points on
  every display. So the element is asked `get_coordinate_scale()` — the DPI of
  the monitor *its own rectangle* is on, two displays at different scales
  being ordinary — and the limits are multiplied by it. It answers 1.0 on
  macOS and means it, and 1.0 for anything that cannot answer, which is the
  old behaviour exactly.
- The flip is refused when above is no better. A popup taller than the space
  over the caret would be flipped and then clamped straight back, which only
  changes which end of it covers the text.
- `tools/caret_probe.py` is how the next bad answer gets found; the survey
  mode is the weak one, since a background application reports no focused
  element and a blank row there means "not asked", not "cannot answer".

## Tray / menu-bar extra

- Same `Menu` model on both OSes: Open Console, Edit Config, Reload Config,
  Keyboard Hook (toggle), Quit.
- The keycap icon artwork is hand-maintained SVG in `art/` (`icon.svg` for the app
  icon, `MenuExtraTemplate.svg` for the macOS menu extra — an AppKit-template glyph:
  line art only, since template rendering keeps only alpha; strokes kept light so the
  tapering side faces don't fuse shut at menu-bar size). `tools/make_icons.py`
  renders both through `tools/svgrender.py` (a pure-stdlib SVG-subset rasterizer that
  runs identically on both OSes) into `keyhac/ui/assets/` — `.ico`, `.icns`, and the
  menu-extra PNG pair (deliberately bitmaps, not runtime-loaded SVG: macOS caches a
  system-side rasterization of vector status-item images by file identity).

## Macro record/playback

- keyhac-mac's design on both OSes: a dedicated replay event source, and replayed
  keys re-enter the keymap (recorded bindings expand on playback).
- keyhac-win's normalization rules in `core/replay.py`: drop unmatched downs,
  1000-event cap, release-modifiers-before-play.

## Window actions

- `MoveWindow`: keyhac-mac's direction/edge/multi-monitor logic in core, backed by
  `Window.set_frame` (SetWindowPos / AXPosition+AXSize). Reads windows on the UI
  thread, computes on the worker — the `ThreadedAction` pattern.
- `SnapWindow(position, ratio=0.5)`: left/right/top/bottom/full tiling within the
  screen's **work area**; a plain main-thread action (no edge scan, and the work-area
  source on macOS is AppKit — UI-thread only).
- `ActivateWindow(app=, title=)`: on Windows, `Window.activate()` attaches to
  **both** the foreground and target threads (the classic single attach is no longer
  honored by Windows 11 under an armed foreground lock); on macOS it writes
  AXFrontmost, with the cooperative `activateWithOptions:` as fallback (macOS 14+
  ignores the cooperative call when the caller is not the active app).

## Maximized and full screen (issue #157)

keyhac-win had `isMaximized()`/`maximize()` (pyauto: `IsZoomed`,
`WM_SYSCOMMAND`/`SC_MAXIMIZE`); keyhac-mac had neither, only a sample that
pressed the zoom button. Keyhac2 lost them in the port. Bringing them back
meant first deciding what "maximized" is on macOS, which has two states that
look like it. Everything below was measured on macOS 27.0.1 (MacBook with a
notch, 1710×1112) against TextEdit, Chrome and the test helper.

- **One state at a time, because the OS layers them.** Minimized and full
  screen *cover* the window's placement (normal or maximized) and hand it
  back unchanged: full screen entered from Fill comes back filled, entered
  from a normal frame comes back normal, and while it is up Window > Fill is
  disabled. "Full screen is a bigger maximize" fails the second case. Windows
  is the same shape — minimizing a maximized window clears `IsZoomed` and
  keeps "restore to maximized" in `WINDOWPLACEMENT`. So `is_minimized()`,
  `is_maximized()` and `is_full_screen()` report what is on screen and at
  most one is true, and `restore()` lifts one layer, like `SW_RESTORE`. The
  covered layer ("will come back maximized") is not public: on macOS the only
  hint is a private menu item's enabled state (below), which also speaks only
  for the application's main window. It can be added later as its own
  method without breaking anything.
- **One verb in per state, one way out of all of them.** `minimize()`,
  `maximize()` and `enter_full_screen()` go in; `restore()` is the only way
  out. A first draft had `set_full_screen(bool)` — the shape of the
  `AXFullScreen` attribute — which gave full screen alone a second exit, one
  that answered True on a window that was not in full screen (AX accepts
  writing the value it already has). The only thing it added over
  `restore()` was leaving full screen *without* touching any other state,
  and `if window.is_full_screen(): window.restore()` says that already.
  Every verb returns False when there is nothing to do, and otherwise
  whether the change was made — read back from the window, except where
  macOS animates (Fill, Return to Previous Size), whose result cannot be
  checked yet when the call returns and is reported as accepted. On Windows
  that meant replacing `ShowWindow`'s return value, which is the window's
  previous visibility and not success, with the state read back.
- **`is_full_screen()` and `enter_full_screen()` are portable but macOS-only
  in effect**, after `class_name`'s precedent. Windows has no OS full-screen
  mode — F11 in a browser is the application drawing borderless over the
  monitor — so the base `False` is the honest answer there, and `SnapWindow`
  can ask it on both OSes.
- **Fill, not Zoom.** Window > Zoom (`NSWindow zoom:`, AX `AXZoomWindow`) is
  the application's: it picks the size and remembers the other one itself,
  with no state another process can read. Chrome's toggled between
  1690×1054 and 1710×1074. Fill (macOS 15+ window tiling) is the OS's: always
  the work area, a "Return to Previous Size", and dragging or an AX frame
  write ends it. Mixing them confuses both: Zoom after Fill put the window
  back at its pre-Fill size while the tiled state stayed on. Since macOS 15
  the green button means full screen (its AX subrole is
  `AXFullScreenButton`); Zoom is its Option-click.
- **Fill has no API; its menu item does.** Nothing in AppKit or AX declares
  it. The OS adds Fill, Center, Move & Resize and Return to Previous Size to
  every application's windows menu, and each item's `AXIdentifier` is its
  action selector: `_zoomFill:`, `_zoomUntile:` (`NSWindow` responds to both;
  the SDK headers declare neither). Pressing the item through AX is public
  API on our side, but the identifier is private and may change, so a
  missing Fill falls back to placing the window on the work area (no
  previous size to return to), and a missing Return to Previous Size makes
  `restore()` return False. The identifiers are the same in TextEdit,
  Chrome and a bare puikit app given a windows menu, and they are not
  localized. A synthesized Fn-Ctrl-F was rejected as a further fallback: a
  keystroke can land somewhere else, turning a failed operation into a wrong
  one.
- **The press needs the application in front, and in front for real.** A
  press that reaches a background application returns success and does
  nothing. Right after an AXFrontmost write it was dropped in 2 of 6 trials;
  waiting until the application reports AXFrontmost (24–48 ms) made it 6 of
  6, hence `_bring_forward`. AXRaise is what makes the target the main window
  Fill acts on.
- **`AXEnabled` on a menu item is stale.** AppKit revalidates items when a
  menu opens, so through AX the value is whatever it was the last time the
  user looked — False for an application just brought forward, with Fill
  working fine. It cannot gate the press, so a fixed-size window is refused
  by `AXSize` not being settable instead.
- **`is_maximized()` is a frame test, because there is nothing else.** The
  window fills the `NSScreen.visibleFrame` of the screen it overlaps most.
  Fill's frame equalled visibleFrame exactly with the Dock auto-hidden
  (no strip reserved for it any more), with the Dock shown at the bottom
  (`984` high) and on the left (`x = 65`). Two settings move it: menu-bar
  auto-hide under a notch makes visibleFrame start at 37.5 while Fill rounds
  to 37 (hence 2 px tolerance), and "Tiled windows have margins"
  (`com.apple.WindowManager` `EnableTiledWindowMargins`) puts Fill 8 px
  inside every edge — both frames are accepted rather than the preference
  read, since it belongs to another application. Menu-bar auto-hide on a Mac
  *without* a notch was not available to measure. A window the user sized to
  exactly the work area by hand counts as maximized; that is the price of
  there being no flag. `AXFullScreen` is checked first because under the
  notch a full-screen window's frame is the work area too.
- **Everything animates, and a frame written mid-animation loses.** Fill and
  Return to Previous Size take about 370 ms, and the AX frame moves through
  the animation, so `is_maximized()` turns true only near its end. A frame
  written before it ends is overwritten, and so is one written for a while
  *after* it: the OS goes on finishing the tile once the frame has stopped
  moving, and put back a frame written 0.2 s after `is_maximized()` turned
  true in 5 of 5 trials, against 0 of 5 at 0.6 s. A `SnapWindow` pressed
  within about a second of a `maximize()` therefore does not stick; nothing
  in AX says when the OS is done, so it is documented, not waited for on
  the main thread. `SnapWindow` likewise never
  restores a maximized window before placing it (restore-then-place came
  back at the pre-Fill size); it relies on the frame write ending Fill, which
  `set_frame` now promises on both OSes. Full screen is different: the AX
  frame jumps to its final value at once, but a request the other way
  within ~0.5 s is accepted and ignored (dropped at 0.4 s, honored from
  0.6 s), and Fill stays ignored for over 0.4 s after leaving. So
  `maximize()` on a full-screen window leaves and *places* the window rather
  than waiting on the main thread — unless it comes back filled already.
  Writing a frame straight after leaving full screen does land.
- **AX reads fail while an application animates.** Coming back from the
  Dock, an application let 0.1 s AX reads time out for 200–400 ms
  (`kAXErrorCannotComplete`), so the menu walk has its own 0.5 s cap; the
  process-wide 0.25 s one (`AX_MESSAGING_TIMEOUT`, raised from 0.1 s in
  issue #175 for exactly this) is for the key path, which `maximize()` is
  not on. The
  walk runs from the end of the menu bar and skips the Apple menu, whose
  Recent Items dwarfs everything else: 5–18 ms in Chrome.
- **AX writes report failure now.** `set_frame` used to drop the AX error,
  and a full-screen window refuses `AXPosition` with `kAXErrorFailure`, so
  `SnapWindow` on one reported success and did nothing.
  `UIElement.set_attribute_value` returns whether the write was accepted.
- **Windows** (written on macOS, then measured on Windows 11 against
  Chrome — the pass is in [testing.md](testing.md)): `is_maximized` is
  `IsZoomed`, `maximize` is `ShowWindow(SW_MAXIMIZE)` read back through
  `IsZoomed`, and `set_frame` leaves the maximized state with `SW_RESTORE`
  before `SetWindowPos`, which otherwise moves the window while it stays
  flagged maximized — the cause of the `SnapWindow` failure on maximized
  Chrome reported in #157: with the `SW_RESTORE` taken out, Chrome stays
  maximized and the snap has no visible effect at all. A window Windows
  snapped itself (Win+arrow, a drag to the edge) has a milder form of the
  same trap, and the reporter saw trouble after Win+arrow too: the window
  does move, but it stays "arranged" (`IsWindowArranged`) wherever it is
  put, and a title-bar double-click takes it back to its size from before
  the snap instead of maximizing it. `SW_RESTORE` ends that
  too, so `set_frame` sends it for either; the cost is the pre-snap frame
  showing for a moment before the write lands. `SetWindowPlacement` would
  avoid the flash but speaks workspace coordinates, which move with a
  taskbar on the top or left. Arranged is not a public state: it is not
  what is on screen (the frame is), only what the OS would do next, and
  `restore()` on a snapped window returns False — there is no layer to
  lift. ShowWindow on another process's window returns once the window has
  changed, so reading the state straight back works.

## Mouse output

- Portable actions over `InputHook.send_mouse`/`cursor_pos`. Buttons/wheels release
  held modifiers (keyhac-win behavior); relative moves are injected as absolute
  positions so pointer acceleration cannot distort them (native on Windows; on macOS
  CG events are inherently absolute and relative moves accumulate onto
  `cursor_pos()`).
- macOS specifics: motion while a button is held posts the *dragged* event type;
  `kCGMouseEventClickState` escalates rapid same-button downs so synthetic
  double-clicks register; wheels scroll 3 lines per notch (Windows default feel).
- One-shot cancel on click: observation-only `WH_MOUSE_LL` on Windows; button-down +
  scrollWheel types join the tap mask on macOS (motion deliberately untapped —
  Python must not sit in the path of every pointer move). Own output is recognized
  via `dwExtraInfo` / event source and ignored.

## IME on/off

- The two OSes model this at different depths, and the API deliberately stops at
  the shallower one. macOS has **one** level — the selected input source — so
  "on" there means *selecting* a Japanese input source, reachable even from a US
  layout. Windows has **two** — the thread's layout/TIP, and the IME's open status
  inside it — and `set_ime_status()` only drives the second. Asking for "on" while
  a plain layout like en-US is active therefore returns `False` instead of
  switching the input language.
- That is a decision, not a gap. Switching the input language is user-visible and
  as heavy as the user's own Win+Space; it is not undone by the matching "off"
  (which closes the IME and leaves the language switched), so a symmetric
  implementation would have to remember and restore the previous `HKL`. Both were
  measured on Windows 11 — the language switch does work through
  `WM_INPUTLANGCHANGEREQUEST` posted to the *focused* window, so this is a choice
  about page rather than about what is possible.
- The asymmetry only reaches users who run an IME language **and** a non-IME one.
  On a Japanese-only setup — the classic one, where 半角/全角 opens and closes the
  only installed IME — every layout satisfies the gate, the two levels collapse
  into one, and the two OSes behave the same. `tests/test_win_ime.py` accounts for
  that configuration: its plain-layout half skips when every installed layout has
  an IME behind it.
- Two Windows-only outcomes survive any language configuration: a window that has
  no input context at all (PuiKit's own windows until a text field wants one) can
  never be turned on, and a TSF-only IME that does not answer IMM32 is the one
  path to `None`.

## Developer reports

The **Advanced** menu writes reports to `diagnostics/`, for working on Keyhac and for
working on a config. There is no config API or MCP tool for them: the menu is the
whole surface. User-facing description: [configuration.md](../configuration.md#profiling).

**What may touch the process.** The main thread runs the keyboard hook, and a stopped
process holds up the whole keyboard. Longest stall of a 1 ms heartbeat in a process
with a 90 MB heap, macOS, measured 2026-11-05:

| Tool | Longest stall |
|---|---|
| nothing (idle) | 1.6 ms |
| `footprint` | 1.6 ms |
| `sample`, one stack per 10 ms | 7.5 ms |
| `sample`, default 1 ms | 18 ms |
| `vmmap --summary` | 740 ms |
| `heap -s` | 950 ms |
| `leaks` | 990 ms |

So a capture runs `sample` at 10 ms. The last three stay something a person chooses
to run from a terminal. `sample` and `footprint` both work on the signed bundle, where
py-spy is refused: they are Apple-signed with the right to inspect a process.

**Profiling (#323).**

- *Samples are weighted by elapsed time.* The sampler needs the GIL to take a sample.
  A main thread busy in Python gets about 40 samples a second instead of the 200 asked
  for, and a C call holding the GIL gets next to none, so counting samples
  under-reports exactly the worst cases. Each sample carries the time since the
  previous one, and the sample taken on stopping accounts for a GIL held up to then.
  The time lands on the stack as it is when the GIL comes back, which can be just after
  the slow call: right function, sometimes the next line.
- *A tight loop of GIL-holding C calls can starve every other thread*, the sampler and
  timers included, for far longer than any one call. (A test doing that took minutes.)
  The report then has few samples, but its times still add up.
- *Key handling is timed on top of sampling*, because a handler of a few milliseconds
  falls between samples and is what a config author asks about. `Keymap.on_key_handled`
  is None outside a capture, so an ordinary key pays for one attribute read.
- *Origin goes by module name for Keyhac, PuiKit and the stdlib*, not by path: a bundle's
  bytecode is compiled at build time and its `co_filename` is still the build machine's.
  config.py and extensions are compiled at run time from real paths.
- *No typed text, since these get attached to issues.* Only bound keys are named. A
  key sending keys is one row whatever the key, and a bound object is named by its
  type, since a `partial`'s repr holds its arguments.

**Memory reports (#324).**

- *The history is always on*, because accumulation is noticed hours after it starts. A
  row is one OS call and `sys.getallocatedblocks()` every ten minutes on a sleeping
  daemon thread, kept in memory for a week, plus one census shortly after startup. No
  file is written until someone asks.
- *`footprint` is the only native tool it runs*: see the table above. Native memory is
  not a corner case. An installed 2.x with a console open showed 795 MB after ten
  minutes, 523 MB of it Core Animation and 103 MB IOSurface, none of which a
  Python-only report could show.
- *The measures are the ones that do not fall when the OS reclaims*: physical footprint
  on macOS, private bytes on Windows. Resident size and working set are shown too, but
  drop under pressure and would hide a leak in the history.
- *Each report collects first*, so cycles merely waiting for a collection do not read as
  growth. Measured with 300k objects, longest heartbeat stall: census 93 ms, `gc.collect`
  24 ms, `tracemalloc.take_snapshot` 62 ms per 100k live allocations. All three hold the
  GIL throughout.
- *The census holds the GIL on purpose.* `gc.get_objects()` references everything, so if
  another thread drops its reference meanwhile, the census holds the last one and the
  object is destroyed on the census's thread. An `NSAutoreleasePool` made on the main
  thread segfaulted that way (found by #325's experiment, with a 7.5 ms stall in exchange
  before the fix). `_census` raises the switch interval so that no thread runs until the
  list is gone. Running it on the main thread in slices would have kept the hook
  responsive, but only moves the problem: COM pointers from a worker would then be
  released on the main thread instead.
- *On a free-threaded Python the census runs on the main thread, whole.* There is no
  GIL for the switch interval to hold, and no other way to stop the other threads, so
  the census reproduction segfaulted on 3.15t. `MemoryReporter` now hands the census to
  the main thread and waits for it. That protects what has to die on the main thread
  (AppKit objects, the hook's, a pool the main thread made), which is most of what is
  thread-bound; a worker's own pool, or a worker's COM pointer, could still end with
  the census if it is let go of in that tenth of a second. The stall is the one the
  GIL build already paid. Under the GIL nothing changed: the switch interval still
  holds every thread.
- *tracemalloc is a menu tick, not a setting.* It costs CPU on every allocation, on the
  key path too, so nothing may leave it on across a restart by accident.

## Data directory and Windows portable mode

`keyhac/core/paths.py` is the single place that decides where `config.py` and the
state files beside it (`extensions/`, `clipboard.json`, `settings.json`) live.
Three ways, first match winning — `main()` resolves once and hands explicit paths
to `Keymap`, `ClipboardHistory` and `Settings`, so nothing downstream re-derives a
default:

1. `--config PATH` — state beside the named config. Existed before this module; a
   sandboxed run must not touch the real `~/.keyhac`.
2. **Portable mode (Windows)** — a `config.py` next to `Keyhac.exe` makes the
   bundle directory the data directory. Straight port of keyhac-win 1.x
   (`keyhac_main.py`: *"exeと同じ位置にある設定ファイルを優先する"*), including
   the opt-in: the file's presence is the whole switch, deleting it reverts to
   `~/.keyhac`. No macOS counterpart — an `.app` is signed and Gatekeeper
   re-validates it, so writing state inside the bundle is not an option.
3. `~/.keyhac` — the default.

- **Bundle detection is by layout, not by name.** `bundle_dir()` calls it a bundle
  when `<dir-of-sys.executable>\app\keyhac\` exists (what `windows_app/build.ps1`
  step 4 assembles). Matching on `Keyhac.exe` instead would break a renamed
  launcher, and — worse — matching on nothing at all would let a stray `config.py`
  beside a venv's `python.exe` switch a source run (`python -m keyhac`) into
  portable mode.
- **A portable data directory can be read-only** (a write-protected stick, or an
  install under Program Files whose `config.py` an admin placed). `Settings` and
  `ClipboardHistory` already log-and-continue on `OSError`; `configure()`'s
  `extensions/` creation now does too, so a read-only directory costs that
  directory and not the config load.
- **Not portable yet:** PuiKit stores the console window's frame under
  `HKCU\Software\PuiKit\FrameAutosave` (`frame_autosave_name="KeyhacConsole"`), and
  the Windows launcher writes `keyhac-error.log` to `~/.keyhac` on a bootstrap
  crash — deliberately, since the bundle directory may be read-only. Both leave a
  trace outside a portable install.

### First-run migration from keyhac-win 1.x

`keyhac/platform/win/migrate.py`. On Windows, on a first run only (no
`~/.keyhac/config.py`, a `%APPDATA%\Keyhac\config.py` present), a `MessageBoxW`
offers to copy the 1.x config across — the move
[migration-from-keyhac-win.md](../migration-from-keyhac-win.md) already prescribes
before translating. It is a prompt rather than a silent copy because the two APIs
are not interchangeable: the copied file will not load until it is translated, and
declining leaves the working stock template. Skipped in `--no-ui` runs (no message
box) and in portable mode (which has a `config.py` by definition). A message box
rather than a PuiKit dialog because this runs before the console window exists —
the same fallback `instance.py`'s already-running notice uses.
