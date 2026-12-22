# CLAUDE.md — Keyhac2

## What this project is

Keyhac2 is the unification of **Keyhac for Windows** (`../keyhac-win`, v1.83) and
**Keyhac for macOS** (`../keyhac-mac`, v1.68): a keyboard customization / macro tool
whose behavior is scripted by the user in Python (`~/.keyhac/config.py`). It has **one
shared Python codebase** for both OSes, with thin per-OS platform modules. All UI is
built on **PuiKit** (`../puikit`), the author's portable Python UI toolkit.

Documentation:

- End-user docs: [README.md](README.md), [doc/](doc/) —
  [installation](doc/installation.md), [configuration](doc/configuration.md),
  [API reference](doc/config-api.md) (generated), migration guides from
  [keyhac-mac](doc/migration-from-keyhac-mac.md) /
  [keyhac-win](doc/migration-from-keyhac-win.md).
- Developer docs: [doc/dev/](doc/dev/) — [overview](doc/dev/overview.md),
  [architecture](doc/dev/architecture.md),
  [platform-layer](doc/dev/platform-layer.md),
  [design-notes](doc/dev/design-notes.md), [puikit](doc/dev/puikit.md),
  [packaging](doc/dev/packaging.md), [testing](doc/dev/testing.md).
- Remaining tasks and open decisions live in the **GitHub issues**
  (`gh issue list`), not in the docs. One exception:
  [doc/dev/next-major.md](doc/dev/next-major.md) is the ledger of breaking API
  changes the additive-only policy defers to the next major release — record
  such ideas there, not as issues.

## Sibling repositories (read-only references)

| Repo | What it is | What to learn from it |
|---|---|---|
| `../keyhac-win` | Python 3.13 + thin C++ launcher. UI via `ckit`, input via `pyauto` (external C++ extension repos, **not present in this checkout**). | Synchronous `WH_KEYBOARD_LL` hook semantics, modifier-state engine, one-shot/multi-stroke logic, hook-recovery, clipboard history, list window UX, full feature set. |
| `../keyhac-mac` | Swift/SwiftUI menu-bar app embedding CPython 3.13 via a C++ bridge. | CGEventTap semantics (re-enable, event-source filtering, deferred-event reordering), AX focus paths, the **modern snake_case config API that Keyhac2 adopted as its baseline**, ThreadedAction model. |
| `../desktop-io` | Reading and driving the desktop, PyPI `desktop-io` (not released yet). Was Keyhac's `desktop_io/` until it became its own repository. | Not read-only: Keyhac's desktop layer. Its own tests cover it; Keyhac's cover Keyhac on top of it. |
| `../puikit` | Pure-Python UI toolkit, PyPI `puikit`. Backends: curses / macOS (PyObjC+AppKit) / Windows (ctypes+Direct2D) / web / memory. | The UI layer for Keyhac2. Its `CLAUDE.md` documents a strict additive API-compatibility policy — all Keyhac2-driven extensions must follow it. |

Feature reference is frozen at win 1.83 / mac 1.68; changes upstream after that are
reviewed one-off.

## Key decisions (rationale in doc/dev/)

1. **Languages**: Python for everything at runtime — the apps embed the
   free-threaded 3.15t (GIL off), as XeFM's do, so shared state needs a lock
   even where the GIL used to make a race rare. Platform bindings via
   **ctypes** (Windows) and **PyObjC** (macOS) — no custom compiled extension modules.
   The only non-Python code is a tiny PEP 587 embedding **launcher** per OS, needed
   for packaging and a stable app identity (macOS Accessibility permission is granted
   per bundle). See [doc/dev/packaging.md](doc/dev/packaging.md).
2. **Key hook**: both OS hooks are *synchronous consume-decisions* running on the main
   thread; the differences (tap re-enable + injected/real event reordering on macOS;
   silent-unhook recovery on Windows) are encapsulated behind one `InputHook`
   interface. See [doc/dev/platform-layer.md](doc/dev/platform-layer.md).
3. **Config API**: keyhac-mac's snake_case API is the base, extended with portable
   focus conditions (`app=`, `title=`) and the keyhac-win features it lacked. One
   `config.py` runs on both OSes; keyhac-win configs require migration. There is no
   separate public API layer between a config and the core, unlike XeFM's. See
   [The public API stays thin](doc/dev/design-notes.md#the-public-api-stays-thin).
4. **PuiKit is extended additively** per its compatibility policy; everything Keyhac2
   needs is in the PyPI release `pyproject.toml` pins. See
   [doc/dev/puikit.md](doc/dev/puikit.md).
5. **Single process, main-thread rule**: the native event loop on the main thread
   services the hook *and* all PuiKit windows. Slow work goes to `ThreadedAction`;
   results come back via `call_on_main_thread`.

## Source layout

```
keyhac/
  core/        # OS-independent: keymap engine, key expressions, input context,
               # actions, clipboard history, replay, config loader, settings, logging
  actions.py   # action objects needing platform/UI wiring (MoveWindow, choosers, ...)
  platform/    # Keyhac's own OS code: instance guard, 1.x migration
  ui/          # PuiKit-based: console, chooser, balloon, tray, runtime (backend holder)
  main.py      # bootstrap: loop setup, hook install, config load
  _config.py   # the config.py template copied on first run
windows_app/   # Keyhac.exe launcher + bundle build (build.ps1)
macos_app/     # Keyhac.app launcher + bundle build (build.sh, create_dmg.sh)
art/           # hand-maintained SVG icon sources (rendered by tools/make_icons.py)
tools/         # icon pipeline, Pages banner render, release scripts, hook_echo diagnostic
```

## Conventions

- Public API is snake_case (keyhac-mac style). No new camelCase API.
- `tests/data/api_snapshot.txt` lists the public API with signatures and status.
  After an intended API change, run `make api-snapshot`, which refuses a breaking
  change within a major version. New API that may still change carries `@preview`
  (`desktop_io.api_marks`). A callback never gains an argument: see
  [The public API stays thin](doc/dev/design-notes.md#the-public-api-stays-thin).
- The desktop layer is **desktop-io** (`../desktop-io`, crftwr/desktop-io): the
  platform hooks, the element tree, waits, clicks, field writes, key output and
  `Runtime`. It never imports `keyhac`. The old names (`keyhac.core.uitree`, ...)
  are aliases for its modules; import from `desktop_io` in new code.
- `keyhac/core/` must not import OS modules (`ctypes.windll`, `AppKit`, `Quartz`,
  Win32 constants). All OS access goes through `desktop_io.platform` interfaces.
- UI code talks to PuiKit only; no direct AppKit/Win32 in `keyhac/ui/`.
- Windows ctypes: every prototype (`argtypes`/`restype`) is declared explicitly —
  mandatory on 64-bit, where the default c_int restype truncates handles (this broke
  `SetWindowsHookExW` with error 126 once).
- Docstrings on the config-facing API are **user documentation**: Google style
  with `Args:`/`Returns:`, no porting history (that goes in comments).
  `doc/config-api.md` is generated from them and committed — run
  `make api-reference` after changing one, `make api-reference-check` verifies
  the two have not drifted. Members that are public only in the naming sense
  (hook callbacks, wiring called by `main()`) carry a `lazydocs: ignore` line;
  `tools/generate_api_reference.py` explains the rules, including which
  docstring shapes lazydocs reads structurally.
- **Japanese translations**: `README.md` and the user docs in `doc/*.md` have
  Japanese translations next to them as `.ja.md` — not `doc/dev/`, and not the
  generated `doc/config-api.md` / `doc/action-api.md`. English is the source.
  When a page with a `.ja.md` changes, update the `.ja.md` **in the same
  commit**; a new user doc gets one too. Links in a `.ja.md` point to the other
  page's `.ja.md` where one exists (`make fix-docs` does it). Style rules and
  the glossary are in [doc/dev/TRANSLATION.md](doc/dev/TRANSLATION.md); run
  `make check-docs` before committing doc changes.
- Tests: pytest (`.venv/bin/python -m pytest`). The engine is tested with scripted
  fakes (no OS needed); UI against PuiKit's `MemoryBackend`; live platform tests and
  harness patterns are described in [doc/dev/testing.md](doc/dev/testing.md).
  A test that takes focus, moves windows, sends real input or changes the
  clipboard or input source is marked `desktop` and runs only in a VM; a test
  of the host-side tooling is `host_only`. A release runs the suite in the VMs
  (`make release-test`), not here.
- **Subtle inherited behaviors are load-bearing** — do not "simplify" them. The list
  (L/R-agnostic `KeyCondition.__eq__`, `force_LR` output, never-emitted user
  modifiers, unmatched-consume in multi-stroke, pass-through-on-error, the three
  keyhac-mac hook bugs fixed in desktop-io's `desktop_io/platform/mac/hook.py` docstring) is in
  [doc/dev/design-notes.md](doc/dev/design-notes.md).
- PuiKit changes are developed in `../puikit` and must respect its additive API
  policy (new capability flags default off; new `Backend` methods get base
  no-op/raise). **Always on a feature branch with a pull request — never commit
  directly to its main.** Keyhac2 depends on the PyPI puikit named by the
  `puikit>=` pin in `pyproject.toml`, which is the only place that floor is
  written; an editable checkout is for puikit development only (set
  `PUIKIT_DIR` in gitignored `Makefile.local`; `make install-puikit` switches
  an existing venv).
- desktop-io changes are developed in `../desktop-io`, on a feature branch with a
  pull request there, and Keyhac's `desktop-io>=` pin in `pyproject.toml` names
  the release it needs. Until desktop-io's first release it is not on PyPI, so
  set `DESKTOP_IO_DIR = ../desktop-io` in `Makefile.local` (`make
  install-desktop-io` switches an existing venv), and Keyhac is not released.
  Its API is part of Keyhac's (`InputContext`, `keymap.ui`, ...), so it follows
  the same additive policy.
- `../keyhac-win` and `../keyhac-mac` are **read-only** references. Never modify them.
- Build/release infra follows XeFM's Makefile/bundle system (the author's shipped
  PuiKit app) — port from it rather than inventing new schemes.

## Status

**Released as 2.0.0 stable** (version in `keyhac/__init__.py`).
The engine, both platform layers, all UI (console / chooser / balloon / tray), the
config API surface, clipboard history, macros, window actions and mouse output are
implemented and live-verified on both macOS and Windows; both native launchers build,
and the macOS bundle is signed/notarized and verified end-to-end. The live
verification record — including which passes caught which real bugs — is in
[doc/dev/testing.md](doc/dev/testing.md).

**AI integration is officially supported** — the MCP endpoint (`keyhac/mcp/`),
the action API (`keymap.ui`, `UINode`) and the authoring skill. It is off unless
the user ticks **AI Integration > MCP Server** in the console or tray menu
(persisted in `settings.json`; there is deliberately no config API), and it
carries the same additive-only expectation as the rest of the public surface.

Two properties of `UINode` are what that expectation is really about — they are
the ceiling on action expressiveness, and changing either breaks every action
already written:

- **Element identity.** Address by `identifier` (DOM id / AutomationId) where
  there is one, since it survives relabelling and localisation; then by role
  plus name or text. `identity_key()` is a different thing — the raw platform
  ref, used only for the DAG dedupe in `get_ui_tree`, and not public shape.
- **Handle lifetime is snapshot.** A `UINode` records what an element *was*; the
  screen moves on and the node does not notice. `reread()` refreshes one
  deliberately. Nodes that quietly re-read themselves were rejected: that hides
  exactly the change per-step preconditions exist to catch. `StaleElement`
  distinguishes *the screen moved* (re-findable) from *the selector is wrong*
  (regenerate the action).

Both are settled. They change only in a major release.

What remains is tracked in the GitHub issues: the deferred features
(i18n, migemo, rich clipboard formats, balloon help UI). The
genuinely-interactive verification passes are through (issue #10, closed), but
they are a **standing pre-release routine**, not a finished backlog — what to
repeat, and what each check is looking for, is in
[doc/dev/testing.md](doc/dev/testing.md).
