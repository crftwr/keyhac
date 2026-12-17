"""Reading and driving other applications' windows on Windows and macOS.

The accessibility tree, input, windows, the clipboard and the keyboard hook, and
the waits, clicks and field writes built on them. Keyhac is built on it, and it
imports nothing of Keyhac's.

Start from `desktop_io.runtime.Runtime`, with the platform objects
`desktop_io.platform.mac` / `.win` `create_platform()` returns. An application
that wants the library's log lines under its own name calls
`desktop_io.log.set_root` before importing anything else from here.
"""
