# Platform layer

The platform layer is desktop-io's (crftwr/desktop-io), which was Keyhac's
`desktop_io/`; the paths here are in that repository. This page stays here until
desktop-io has developer docs of its own.

What is genuinely OS-specific, how the two OSes differ, and the interfaces that hide it.
Everything here is grounded in how keyhac-win (pyauto/`WH_KEYBOARD_LL`) and keyhac-mac
(`CGEventTap`) actually behave in production.

## The honest sync-vs-async comparison

Both hooks give Keyhac a **synchronous consume decision** — the callback's return value
decides whether the physical event is swallowed. The real differences are around the
callback:

| Aspect | Windows (`WH_KEYBOARD_LL`) | macOS (`CGEventTap`, session tap, defaultTap) |
|---|---|---|
| Decision | Return nonzero from hook proc → consumed | Return `None` (or null the event) → consumed |
| Delivery thread | Thread that installed the hook, during its message retrieval | Thread whose run loop holds the tap source (main) |
| Deadline | ~300 ms (`LowLevelHooksTimeout`); exceeded → **silent permanent unhook** | WindowServer timeout → tap **disabled**, but you get `kCGEventTapDisabledByTimeout` and can re-enable |
| Recovery | Nothing tells you. Detect: poll `GetAsyncKeyState` for modifier changes with no callback (keyhac-win `checkSanity`, 4 strikes → reinstall) | Timer polls `CGEvent.tapIsEnabled` + handle the disabled-tap event types → `tapEnable(true)`, reset modifier state |
| Modifier keys | Arrive as normal key down/up (VK_LSHIFT etc.) | Arrive as **`flagsChanged`** — platform layer must synthesize down/up by diffing flag state |
| Injection | `SendInput(batch)` — array injected atomically at the tail of the input queue; ordering vs. physical input is the queue order | `CGEventPost(kCGHIDEventTap)` — posted events re-enter your own tap; **ordering vs. concurrent real events is not guaranteed** |
| Injection bookkeeping | `LLKHF_INJECTED` flag + own `dwExtraInfo` signature to recognize self-injected events | Compare `eventSourceStateID` against private `CGEventSource`s (one for output, one for replay) |
| Ordering fix | keyhac-win trick: `hookCall` — inject a sentinel `vk=0` key-down so a follow-up action runs *inside* the input stream, serialized | keyhac-mac machinery: count pending virtual events; **defer real events** that arrive while virtual ones are in flight; flush deferred events when drained or after a 0.2 s watchdog |
| Repeats | Auto-repeat arrives as repeated key-downs | Same (keyDown with autorepeat flag) |
| Permissions | None (but cannot hook elevated processes' input unless Keyhac runs elevated — document, don't solve) | **Accessibility permission required** (`AXIsProcessTrustedWithOptions` with prompt); granted per app bundle |
| Keyboard layout | `GetKeyboardType(0) == 7` → JIS table | `KBGetLayoutType(LMGetKbdType())` → ANSI / JIS / ISO |

Consequences for the shared engine:

1. The engine is written against *synchronous dispatch with a deadline*: user callables
   run inline only if trivially fast; anything else must be a `ThreadedAction`.
2. Modifier state is **tracked by Keyhac, not read from the OS** (both predecessors do
   this), with periodic reconciliation against reality (`GetAsyncKeyState` /
   post-restore reset) to fix stuck modifiers.
3. Self-injected events are tagged by the platform (`KeyEvent.kind` below) so the engine
   ignores its own output but *does* re-process replayed macros (keyhac-mac's
   replay-source design — adopted for both OSes; on Windows, distinguish via two
   `dwExtraInfo` signatures).
4. Another program's synthesized keys count as the person's, so bindings apply to them.
   A program on `desktop_io` whose keys are meant for the application as they are sets
   `InputHook.as_is`; its output then carries a mark of its own (`AS_IS_MARK`, `0x44494F01`, in
   `dwExtraInfo` on Windows and in `kCGEventSourceUserData` on macOS) that every hook of
   the package lets through. Seen with Yorozu: its Ctrl-A and Ctrl-V were translated by a
   Keyhac running beside it, and text went into the wrong place.

## Interfaces (`desktop_io/platform/base.py`)

`desktop_io/platform/base.py` is the authoritative definition (docstrings included);
summary of the surface:

- **`KeyEvent`** — `vk` (OS-native virtual key code), `down`,
  `kind` (`"real" | "own" | "replay"`).
- **`Focus`** — portable focus snapshot: `app_name`, `pid`, `window_title`,
  `class_name` (Windows), `path`, `element`, `native`. Unknown attributes forward to
  `.native` (keyhac-mac config compatibility).
- **`InputHook`** — `install(on_key, on_restored, on_mouse=None)` / `uninstall` /
  `installed`; `send(events, replay=False)` (batch of `(vk, down)`; the platform
  handles atomicity, ordering and self-event tagging); `send_text(s)`;
  `send_mouse(events, replay=False)` / `cursor_pos()`; `keyboard_layout()`
  (`"ansi" | "jis" | "iso"`); `char_for_key(vk, mod)` — the character a key
  produces on the *active* layout, asked of the OS rather than tabled
  (`NSEvent.eventWithCGEvent_(...).characters` / `ToUnicodeEx`), for the one
  caller that has to reconstruct typed text from hook events: the candidate
  window's filter field (`Runtime.char_for_key` takes it to the event-loop
  thread: on macOS it reads the input source, which macOS 27 allows only
  there); `check_health()` (periodic-timer driven recovery);
  `hold_input(on_asked)` / `release_input()` where `can_hold` (macOS,
  Windows) — the person's keys and clicks dropped, never replayed, while a
  program acts in front of them, the first of either calling `on_asked`,
  after which what the program sends raises `InputReclaimed` (Yorozu, which
  borrows the foreground; Keyhac does not use it).
- **`FocusProvider`** — `get_focus() -> Focus | None`.
- **`EventLoop`** — `run` / `stop` / `call_later(delay_seconds, func)`; in UI mode
  the PuiKit backend fills this role, in `--no-ui` mode a per-OS minimal loop does.
- **`ClipboardProvider`** — `get_text` / `set_text` / `poll()` (change detection;
  sequence number on Windows, changeCount on macOS).
- **`AppControl`** — `activate_pid`, `launch`, `edit_file(path, editor=None)`.
  On Windows, `launch` looks a bare name up in the Start menu first
  (`desktop_io/platform/win/startmenu.py`).
- **`Window` / `WindowProvider`** — portable window objects and
  find/enumerate/activate/geometry queries (`screen_frames`, `screen_work_frames`,
  `window_frames`); thread contract documented in
  [../configuration.md](../configuration.md#windows-screens-and-applications).
- **`ImeProvider`** — `get_status()` (tri-state: on / off / `None` = could not
  ask) and `set_status(on)`. Deliberately window-less: Windows reaches the state
  through a window handle, macOS has only "the current input source", so a window
  argument would split the contract between the two OSes. See
  [../configuration.md](../configuration.md#ime).

## Windows implementation notes (`desktop_io/platform/win/`, ctypes)

Reimplements what pyauto provided, in ctypes (PuiKit's `_win32_native.py` shows the
house style for raw-ctypes Win32/COM):

- **Hook**: `SetWindowsHookExW(WH_KEYBOARD_LL, proc, hInstance, 0)`. The `HOOKPROC`
  ctypes callback object must be kept referenced for the process lifetime. Read
  `KBDLLHOOKSTRUCT` (vkCode, flags, dwExtraInfo). `CallNextHookEx` on pass-through;
  return 1 to consume. Keep the callback *minimal*: normalize → engine → return.
- **Recovery**: 100 ms timer runs `checkSanity` (port from keyhac-win
  `keyhac_keymap.py:1427`): snapshot `GetAsyncKeyState` for all modifier vks; 4
  consecutive changes without an intervening hook callback ⇒ unhook + rehook.
- **Injection**: `SendInput` with `INPUT[]` batches; `KEYEVENTF_KEYUP`,
  `KEYEVENTF_EXTENDEDKEY` where required; `dwExtraInfo` = signature A (own) /
  signature B (replay). Port keyhac-win's rules:
  - output uses **left-hand** physical modifiers (`force_LR`),
  - user modifiers are never physically emitted,
  - lone Win/Alt cancellation: inject a benign `VK_LCONTROL` tap ("poison pill") before
    modifier release / before running a callable (prevents Start menu / menu-bar focus),
  - `hook_call(func)`: inject sentinel `vk=0` down; run `func` when the sentinel arrives
    in the hook (serializes paste-after-focus-change with real input).
- **Focus/windows**: `GetForegroundWindow`/`GetFocus`-equivalent via
  `GetGUIThreadInfo`, `GetWindowTextW`, class name, exe name via
  `QueryFullProcessImageNameW`; enumeration `EnumWindows`; actions
  `SetForegroundWindow` (+ the attach-thread-input force fallback keyhac-win uses),
  `GetWindowRect`/`SetWindowPos`, `ShowWindow`, `PostMessage(WM_SYSCOMMAND, SC_CLOSE)`.
- **Clipboard**: `AddClipboardFormatListener` on a message-only window →
  `WM_CLIPBOARDUPDATE` (event-driven; keyhac-win moved to this in 1.75). Text via
  `CF_UNICODETEXT`; optionally capture `CF_HTML`/`CF_DIB` payloads for history fidelity.
- **IME**: `ImmGetDefaultIMEWnd(focused window)` → `WM_IME_CONTROL` with
  `IMC_GETOPENSTATUS`/`IMC_SETOPENSTATUS` — the route pyauto used, and the only one
  that crosses a process boundary (an `HIMC` is process-local). The window is the
  one `GetGUIThreadInfo(foreground thread).hwndFocus` names, **not** the foreground
  window: a frame and the control focused inside it hand back *different* default
  IME windows, and only the focused one carries the live state — the frame's stays
  frozen, so asking it reads a flag nothing consumes and writing to it changes
  nothing the user can see. Measured on Windows 11 with Notepad; it is what the
  first Windows pass corrected (`doc/dev/testing.md`). Both calls are further gated
  on `ImmGetProperty(hkl, IGP_CONVERSION)` being non-zero, i.e. the layout the
  focused window types under actually has an IME: IMM32 stores an open status even
  under en-US, where it composes nothing and is dropped at the next layout switch.
  `ImmIsIME()` cannot make that distinction — on that machine it answers true for
  the US layout too — and `ImmGetDescription()`/`ImmGetIMEFileName()` are empty even
  for Microsoft IME, which is a TSF text service with no IMM32 IME file. Sent with
  `SendMessageTimeout(SMTO_NORMAL | SMTO_ABORTIFHUNG, 100 ms)`, **not**
  `SendMessage`: this runs on the main thread inside the `WH_KEYBOARD_LL` callback,
  and a hung target would stall the hook past `LowLevelHooksTimeout` (300 ms) and
  get it silently unhooked. A TSF-only IME may not answer IMM32 at all, which is
  what `None` reports.
- **UI Automation into a hung application** (issue #171): the shared client is
  `CUIAutomation8`, with `ConnectionTimeout` and `TransactionTimeout` set to
  250 ms. Without them, a read into an application that had stopped pumping
  waited for as long as the application stayed stopped. That was 23 s
  measured, on the thread that services the hook. A call the ceiling cuts
  short raises `Unresponsive`, which ends the read it interrupts - a walk or a
  text read pays the limit once, not once per element - and the focus walk
  catches it and returns the window-level path. A key event may pay at most
  one: the engine opens a budget around each, the first timeout spends it,
  and every later call in the same event raises without being made (the
  focus read and a bound function's reads together). Waits catch
  `Unresponsive` as "not yet" and ask again. **Accepted, not fixed**: focus moving into a hung
  application costs the first key one timeout (~270 ms measured, under the
  300 ms budget). While the application is hung, its focus path stops at the
  window, so a `focus_path_pattern` that names a control below the window does
  not match until it answers again. Moving the path walk off the hook thread
  was considered and rejected as complexity out of proportion to an
  ill-behaved application.
- **Caret**: `GetGUIThreadInfo().rcCaret` + `ClientToScreen` (balloon placement).
- **Mouse**: `WH_MOUSE_LL` for one-shot cancellation on click
  (observation-only; own output recognized by dwExtraInfo); `SendInput` mouse
  events for output commands, relative moves injected as absolute
  virtual-desktop positions so pointer acceleration cannot distort them.

## macOS implementation notes (`desktop_io/platform/mac/`, PyObjC)

Reimplements keyhac-mac's Swift `KeyhacCore_Hook/UIElement/Clipboard` in Python.
`pyobjc-framework-Quartz` exposes `CGEventTapCreate`/`CGEventPost`;
`pyobjc-framework-ApplicationServices` exposes `AXUIElement*` (both proven live —
a few AX calls need `objc.loadBundleFunctions`-style care).

- **Tap**: `CGEventTapCreate(kCGSessionEventTap, kCGHeadInsertEventTap,
  kCGEventTapOptionDefault, mask(keyDown|keyUp|flagsChanged), callback, None)`; wrap in
  `CFMachPortCreateRunLoopSource`, add to main run loop, common modes. In the callback:
  handle `kCGEventTapDisabledByTimeout/ByUserInput` (re-enable, notify engine); map
  `flagsChanged` to synthetic down/up by diffing `CGEventFlags` per modifier.
  The callback is a plain PyObjC callable. pyobjc before 13.1 leaked every
  CGEvent a Python tap callback returned (ronaldoussoren/pyobjc#695) - ~1.4 KB
  per keystroke passed through, 400 MB after two days of typing - which is why
  `pyproject.toml` requires 13.1.
- **Source filtering**: two private `CGEventSource`s (own / replay); compare each
  incoming event's `kCGEventSourceStateID` to classify `KeyEvent.kind` (port of
  keyhac-mac `KeyhacCore_Hook.swift:278`).
- **Ordering**: port the pending/deferred machinery verbatim — count in-flight posted
  events; buffer real events arriving meanwhile; flush on drain or 0.2 s watchdog.
  This is subtle, battle-tested code; treat keyhac-mac's Swift as the spec.
  Also port: rewriting modifier flags on passed-through events from tracked virtual
  modifier state, and the `hookRestored` → modifier reset path.
- **Permissions**: `AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})`
  gate before install; recheck when the user toggles the hook in the console.
- **Focus**: `AXUIElementCreateSystemWide()` → focused app → `AXFocusedUIElement`;
  build the focus-path string exactly as keyhac-mac (`AXRole(AXTitle)/...`, transliterate
  unsafe chars) for `focus_path_pattern` compat; expose portable `app_name` (running-app
  localized name), `pid`, `window_title` (walk to `AXWindow`, read `AXTitle`).
  Set `AXUIElementSetMessagingTimeout` small — a hung app must not stall key dispatch.
  Set on the system-wide element it is the **process-wide default** for every AX
  element (measured, issue #175), so `AX_MESSAGING_TIMEOUT` (0.25 s) bounds every
  read Keyhac makes unless an element sets its own (the menu walk's 0.5 s). A read
  it cuts short (`kAXErrorCannotComplete`) raises `Unresponsive` from the element
  API, and a key event may pay one; `get_focus` stops there and matches on the
  application alone. The `Window` API reads a timeout as "no value", as Win32
  window operations do. Measured: the AX default is ~1.5 s, and the event tap is
  disabled after a callback stalls 1.0–1.5 s.
- **UIElement**: port the attribute get/set/action API (marshalling AXValue types) —
  users script window moves and app automation with it (keyhac-mac's `MoveWindow` uses
  `AXPosition`).
- **Clipboard**: poll `NSPasteboard.general.changeCount` on the ~1 s health timer tick
  (keyhac-mac polls at 30 Hz — reduce; clipboard history does not need 33 ms latency).
- **Injection**: `CGEventCreateKeyboardEvent` + `CGEventPost(kCGHIDEventTap)` with the
  proper source; set flags from tracked virtual modifiers.
- **Mouse**: output via `CGEventCreateMouseEvent` /
  `CGEventCreateScrollWheelEvent` posted from the same private sources. CG
  mouse events are inherently absolute, so relative moves accumulate onto
  `cursor_pos()` (the Windows relative-as-absolute scheme for free); motion
  while a button is held — ours, or physical via
  `CGEventSourceButtonState` — posts the button's *dragged* type;
  `kCGMouseEventClickState` escalates for rapid same-button downs so
  synthetic double-clicks register (the OS click timer only serves hardware
  events); wheels scroll 3 lines per notch (Windows default feel), exact
  value in the fixed-point delta fields. One-shot cancellation: button-down
  + scrollWheel types join the tap mask (motion deliberately not — Python
  would sit in the path of every pointer movement); mouse events are never
  consumed and never enter the key deferral queue, and own output is
  recognized by event source, mirroring the WH_MOUSE_LL rules. The one
  exception is `hold_input`: while it holds, a physical button-down is
  dropped, and so is its up, which is why the up types are tapped too. Keys
  pressed meanwhile are dropped before the deferral queue, with their ups;
  the keys pass again once released, or `HOLD_GRACE` (1 s) after the person
  asked at the latest. On Windows the low-level hooks do the same, returning
  1 for what is dropped; clicks only where `WH_MOUSE_LL` is installed (with
  `on_mouse`).

- **IME**: Text Input Sources (Carbon TIS), which PyObjC does not wrap — reached
  by ctypes against `Carbon.framework`, as `keyboard_layout()` already does.
  On/off is read off `kTISPropertyInputModeID` of the current source rather than
  its bundle id, which is what makes it IME-agnostic: Kotoeri, Google IME and ATOK
  all report `com.apple.inputmethod.Japanese*` / `.Roman`. Turning it *off* prefers
  the current method's Roman mode but falls back to
  `TISCopyCurrentASCIICapableKeyboardLayoutInputSource()`, because that Roman mode
  is disabled on a default Japanese setup and `TISSelectInputSource` refuses a
  disabled source with OSStatus −50 (measured, not assumed). CoreFoundation is
  called through ctypes too, so ownership of the `+1` references the Copy/Create
  functions return stays explicit.

## Keycode & layout strategy

- Engine-level key names are **portable strings** (`"A"`, `"Semicolon"`, `"F13"`,
  `"Cmd"`, `"Win"`, …). `desktop_io/vk.py` owns two per-OS tables mapping name ↔ native vk,
  with US/JIS variants chosen via `InputHook.keyboard_layout()` (both predecessors
  already ship these tables; merge them: keyhac-win `str_vk_table_*`, keyhac-mac
  `keyhac_const.py` + `keyhac_key.py`).
- `KeyCondition` stores native vks at parse time (fast hook-path comparisons stay int).
- Raw codes remain expressible as `"(123)"` for unmapped keys.
- ISO layout on macOS: the ANSI table, plus `Section` (`0x0A`, in every Mac layout's
  table). macOS reportedly swaps `0x0A` and `0x32` on a keyboard whose type is ISO.
  Keyhac does not correct that, on input or on output, so a name stays tied to the
  code and the character that code maps to. **Not verified under ISO** (issue #22): a
  Tart macOS 27 guest could not be made ISO, because its virtual keyboards stayed at
  type 198 through `com.apple.keyboardtype.plist`, `hidutil`'s `StandardType` and
  `CGEventSourceSetKeyboardType`. What the guest did show, under ANSI: both codes
  reach the tap unchanged, whether real or posted. A real event's keyboard type is 0
  at a `kCGHIDEventTap` tap and 198 at a `kCGSessionEventTap` tap, so if the swap
  happens in that span, output posted at `kCGHIDEventTap` could be affected too.
  Check that on ISO hardware.

## What is deliberately NOT platform-abstracted

- `UIElement` (macOS AX automation) and the Win32 `Window` wrapper are exposed to
  configs as **platform-native objects** (via `Focus.native`). Pretending a common
  automation API exists would be false; configs that use them are platform-branched by
  nature.
- `shell_execute(verb=...)` semantics are Windows-flavored; on macOS it degrades to
  `open` / `NSWorkspace` equivalents with documented behavior.
