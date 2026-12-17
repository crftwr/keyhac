"""Keyhac's keystroke-recording actions, beside the actions of
`desktop_io.action`, which were defined here before they moved."""

from desktop_io.action import (
    ActionCancelled, InputText, LaunchApplication, ThreadedAction, current_action,
)


class StartRecordingKeys:
    """Start recording keystrokes into the replay buffer.

    Bind it to a key; the recording is played back by PlaybackRecordedKeys.
    """

    def __repr__(self):
        return "StartRecordingKeys()"

    def __call__(self):
        from keyhac.core.keymap import Keymap
        Keymap.get_instance().replay_buffer.start_recording()


class StopRecordingKeys:
    """Stop recording and normalize the buffer."""

    def __repr__(self):
        return "StopRecordingKeys()"

    def __call__(self):
        from keyhac.core.keymap import Keymap
        Keymap.get_instance().replay_buffer.stop_recording()


class ToggleRecordingKeys:
    """Toggle keystroke recording."""

    def __repr__(self):
        return "ToggleRecordingKeys()"

    def __call__(self):
        from keyhac.core.keymap import Keymap
        Keymap.get_instance().replay_buffer.toggle_recording()


class PlaybackRecordedKeys:
    """Play back the recorded keystrokes.

    The replayed keys run back through the keymap, so recorded bindings expand
    again on playback.
    """

    def __repr__(self):
        return "PlaybackRecordedKeys()"

    def __call__(self):
        from keyhac.core.keymap import Keymap
        Keymap.get_instance().replay_buffer.playback()
