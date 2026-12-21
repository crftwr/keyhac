"""InputContext - batched virtual key output.

Ported from keyhac-mac keyhac_input.py.  Differences:
- serializes against the hook via the Keymap engine lock (RLock) instead of a
  native Hook.acquire_lock
- flushes through the platform InputHook.send() batch API
"""

from desktop_io.const import *
from desktop_io.key import KeyCondition
from desktop_io.vk import KeyNames, get_key_names
from desktop_io import log
from desktop_io.api_marks import preview

logger = log.getLogger("Input")


def _format_item(item) -> str:
    """One queued item as readable text, for the SEND debug log."""
    if item[0] == "text":
        return f"text({item[1]!r})"
    if item[0] == "mouse":
        return f"mouse{item[1]!r}"
    vk, down = item
    return ("D-" if down else "U-") + get_key_names().vk_to_str(vk)


class InputContext:
    """A context manager to send virtual key strokes.

    Key events are accumulated and sent as one batch when the context exits.
    Physically held modifiers are released around the batch and restored
    afterwards, so ``ctx.send_key("Ctrl-C")`` works even while the modifiers
    of the binding that triggered it are still down.

    Sending is where the batch *ends*, not where it arrives: the events are
    queued for the application to pick up later.  So anything the action does
    after the context exits - changing the IME state, activating another
    window - takes effect while the keys are still in flight, and lands
    first.  ``keymap.set_ime_status(False)`` around a ``send_key`` batch is
    the trap this makes: the matching restore wins the race and the keys are
    composed by the IME after all.  Send literal text with ``send_text()``,
    which the IME does not intercept, and leave IME changes standing rather
    than undoing them in the same action.

    ``keymap.get_input_context()`` creates one.  It is safe to use from a
    ThreadedAction worker thread.

    ```python
    with keymap.get_input_context() as ctx:
        ctx.send_key("Cmd-Left")
        ctx.send_key("Cmd-Shift-Right")
    ```
    """

    def __init__(self, keymap, replay: bool = False):
        """Created by keymap.get_input_context().

        lazydocs: ignore
        """
        self._keymap = keymap
        self._replay = replay
        self._entered = False
        self._input_seq: list[tuple[int, bool]] = []  # (vk, down)

    def __enter__(self):
        self._keymap._lock.acquire()
        self._entered = True

        # Need to read the modifier state after taking the lock
        self._real_modifier = self._keymap._modifier
        self._virtual_modifier = self._real_modifier
        self._vk_mod_map = self._keymap._vk_mod_map
        return self

    def __exit__(self, exc_type, exc_value, tb):
        # Flush even when an exception occurred, so partially-sent modifier
        # state is always restored (keyhac-mac behavior).
        try:
            self._flush()
        finally:
            self._entered = False
            self._keymap._lock.release()

    def __str__(self):
        return str(self._input_seq)

    def send_key(self, s: str) -> None:
        """Send a key stroke from a key expression.

        Args:
            s: A key expression, e.g. "Cmd-Left", "D-Shift" (key down only)
                or "U-Shift" (key up only).  Modifiers go out as their
                left-side keys.

        Raises:
            ValueError: Used outside the context, or the expression names an
                unknown modifier or key.
        """
        if not self._entered:
            raise ValueError("Not in the context.")

        names = get_key_names()
        s = s.upper()

        mod = 0
        down = None

        token_list = s.split("-")

        for token in token_list[:-1]:
            token = token.strip()
            try:
                # Output always resolves to the physical left-side modifier
                mod |= KeyNames.str_to_mod(token, force_LR=True)
            except ValueError:
                if token == "D":
                    down = True
                elif token == "U":
                    down = False
                else:
                    raise ValueError(f"Unknown modifier: {token}") from None

        vk = names.str_to_vk(token_list[-1].strip())

        self.send_modifier_keys(mod)

        if down is True:
            self._input_seq.append((vk, True))
        elif down is False:
            self._input_seq.append((vk, False))
        else:
            self._input_seq.append((vk, True))
            self._input_seq.append((vk, False))

    def send_key_by_vk(self, vk: int, down: bool = True) -> None:
        """Send a key stroke by virtual key code.

        Args:
            vk: Virtual key code.
            down: True for key down, False for key up.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self._input_seq.append((vk, down))

    def send_text(self, s: str) -> None:
        """Type a literal string, whatever characters it holds.

        Like an unmodified send_key, held modifiers are released first (and
        restored when the context exits) - otherwise e.g. a physically held Fn
        turns the injected keystrokes into macOS system shortcuts (Fn/Globe-A
        opens the Dock).

        Args:
            s: The text to type.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self.send_modifier_keys(0)
        self._input_seq.append(("text", s))

    def send_mouse_move(self, dx: int, dy: int) -> None:
        """Move the mouse cursor by a relative offset.

        Injected as an absolute position, so pointer acceleration cannot
        distort the distance.  Unlike buttons and wheels, held modifiers stay
        held (keyhac-win behavior).

        Args:
            dx: Horizontal offset in pixels, positive = right.
            dy: Vertical offset in pixels, positive = down.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self._input_seq.append(("mouse", ("move", dx, dy)))

    @preview
    def send_mouse_move_to(self, x: int, y: int) -> None:
        """Move the mouse cursor to a place on the screen.

        Where `send_mouse_move` adds a distance to wherever the cursor is when
        the move goes out, this goes to the place whatever the hand on the
        mouse did meanwhile: what clicks a control it has hit-tested should use
        it. Held modifiers stay held, as for `send_mouse_move`.

        Args:
            x: Horizontal position, in the space `cursor_pos()` and
                `screen_frames()` report: pixels from the top left.
            y: Vertical position, likewise.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self._input_seq.append(("mouse", ("to", int(round(x)), int(round(y)))))

    def send_mouse_button(self, button: str = "left",
                          down: bool | None = None) -> None:
        """Press, release or click a mouse button.

        Held modifiers are released first and restored when the context exits,
        so a modifier-bound click does not turn into a modified click
        (keyhac-win behavior).

        Args:
            button: "left", "right" or "middle".
            down: True to press, False to release, None to click.

        Raises:
            ValueError: Used outside the context, or an unknown button name.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        if button not in ("left", "right", "middle"):
            raise ValueError(f'Mouse button must be "left", "right" or '
                             f'"middle", not {button!r}')
        self.send_modifier_keys(0)
        if down is None:
            self._input_seq.append(("mouse", (button, True)))
            self._input_seq.append(("mouse", (button, False)))
        else:
            self._input_seq.append(("mouse", (button, down)))

    def send_mouse_wheel(self, notches: float) -> None:
        """Turn the vertical mouse wheel.

        Held modifiers are released first, like send_mouse_button.

        Args:
            notches: Wheel notches; positive = away from you, 1.0 = one notch.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self.send_modifier_keys(0)
        self._input_seq.append(("mouse", ("wheel", notches)))

    def send_mouse_horizontal_wheel(self, notches: float) -> None:
        """Turn the horizontal mouse wheel.

        Args:
            notches: Wheel notches; positive = right, 1.0 = one notch.

        Raises:
            ValueError: Used outside the context.
        """
        if not self._entered:
            raise ValueError("Not in the context.")
        self.send_modifier_keys(0)
        self._input_seq.append(("mouse", ("hwheel", notches)))

    def send_modifier_keys(self, mod: int) -> None:
        """Emit modifier key downs/ups so the virtual modifier state matches
        the target state `mod`.

        lazydocs: ignore
        """

        # A lone Win or Alt press means something to Windows by itself - the
        # Start menu opens, the menu bar takes focus - and reconciling the
        # modifiers around a batch produces exactly that shape: the key goes
        # up (and later down again) with nothing pressed in between, because
        # what the user actually pressed was consumed.  A Ctrl tap between the
        # two loops below is what marks the modifier as used.  Port of
        # keyhac-win setInput_Modifier's cancel_oneshot_win_alt; macOS has no
        # such behavior to cancel, and the tap would be pure noise there.
        # Both states are read through the same filter the emit loops below
        # apply: a user modifier held alongside is never sent, so it neither
        # makes the Alt non-lone nor fences it.  In replay mode the original
        # key is reproduced, so there the user bits do count.
        mask = ~0 if self._replay else ~MODKEY_USER_ALL
        virtual = self._virtual_modifier & mask
        target = mod & mask

        cancel_win_alt = False
        if self._keymap.platform == "windows":
            if target == 0 and (mod_eq(virtual, MODKEY_ALT)
                                or mod_eq(virtual, MODKEY_WIN)):
                cancel_win_alt = True
            elif virtual == 0 and (mod_eq(target, MODKEY_ALT)
                                   or mod_eq(target, MODKEY_WIN)):
                cancel_win_alt = True

        # Key down modifiers that are missing
        for vk, modkey in self._vk_mod_map.items():
            # User modifiers are never physically emitted (except in replay
            # mode, where the original key must be reproduced)
            if (modkey & MODKEY_USER_ALL) and not self._replay:
                continue
            if not (modkey & self._virtual_modifier) and (modkey & mod):
                self._input_seq.append((vk, True))
                self._virtual_modifier |= modkey

        if cancel_win_alt:
            ctrl_vk = get_key_names().str_to_vk("LCtrl")
            self._input_seq.append((ctrl_vk, True))
            self._input_seq.append((ctrl_vk, False))

        # Key up modifiers that must not be held
        for vk, modkey in self._vk_mod_map.items():
            if (modkey & MODKEY_USER_ALL) and not self._replay:
                continue
            if (modkey & self._virtual_modifier) and not (modkey & mod):
                self._input_seq.append((vk, False))
                self._virtual_modifier &= ~modkey

    def _divert(self, seq) -> list:
        """Hand key output to the window holding the keyboard, and return what
        is left for the OS.

        A chooser that has no OS keyboard focus would never see an injected
        key - the OS delivers it to the application underneath, which is
        exactly where it must not land (issue #155).  So non-modifier keys
        and text go to the grab instead, each key with the modifiers in force
        at that point of the batch, which is the combination the OS would
        have seen.  Key ups are dropped: the grab acts on downs.

        Modifier keys and the mouse still go out.  The modifiers are the
        batch reconciling itself with what is physically held - the OS saw
        those keys go down, and has to see them restored - and on Windows
        that reconciliation is also what carries the Ctrl tap that keeps a
        lone Alt or Win from opening a menu.
        """
        mod = self._real_modifier & ~MODKEY_USER_ALL
        on_key = self._keymap._modal_input
        on_text = self._keymap._modal_text
        rest, diverted = [], []
        for item in seq:
            if item[0] == "mouse":
                rest.append(item)
            elif item[0] == "text":
                diverted.append(item)
                if on_text is not None:
                    on_text(item[1])
            else:
                vk, down = item
                # A user modifier's key is never emitted as a modifier, so
                # when it is in the batch it is the key itself - SandS's
                # Space, sent from its one-shot binding.
                modkey = self._vk_mod_map.get(vk, 0) & ~MODKEY_USER_ALL
                if modkey:
                    mod = (mod | modkey) if down else (mod & ~modkey)
                    rest.append(item)
                elif down:
                    diverted.append(item)
                    on_key(KeyCondition(vk, mod & ~MODKEY_USER_ALL))
        if diverted:
            logger.debug("CHOOSER  : " + " ".join(_format_item(i) for i in diverted))
        return rest

    def _flush(self):
        self.send_modifier_keys(self._real_modifier)
        seq, self._input_seq = self._input_seq, []

        # What actually leaves Keyhac, before it is split into platform
        # batches - the counterpart of keyhac-win's "OUT :" line.  Without it
        # the log shows which action ran but not one byte of what it emitted,
        # and questions like "is the modifier released around this batch?"
        # cannot be answered from a log at all.
        if seq and not self._replay and self._keymap._modal_input is not None:
            seq = self._divert(seq)

        if seq:
            logger.debug("SEND     : " + " ".join(_format_item(i) for i in seq))

        # Consecutive items of one kind go out as one platform batch; a kind
        # change flushes, so overall ordering is preserved across the key /
        # text / mouse channels.
        keys = []
        mouse = []

        def flush_keys():
            if keys:
                self._keymap._hook.send(list(keys), replay=self._replay)
                keys.clear()

        def flush_mouse():
            if mouse:
                self._keymap._hook.send_mouse(list(mouse), replay=self._replay)
                mouse.clear()

        for item in seq:
            if item[0] == "text":
                flush_keys()
                flush_mouse()
                self._keymap._hook.send_text(item[1])
            elif item[0] == "mouse":
                flush_keys()
                mouse.append(item[1])
            else:
                flush_mouse()
                keys.append(item)
        flush_keys()
        flush_mouse()
