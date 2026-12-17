"""Windows platform implementation (ctypes).

STATUS: verified live on Windows - hook consume decisions, injection,
sanity-check re-install, clipboard, send_text, mouse output, window/app
control, UIA focus paths.  See doc/dev/testing.md for what was run
and how.
"""


def create_platform():
    from desktop_io.platform.win.hook import WinInputHook
    from desktop_io.platform.win.focus import WinFocusProvider
    from desktop_io.platform.win.loop import WinEventLoop
    return WinInputHook(), WinFocusProvider(), WinEventLoop()


def worker_thread_context():
    """The COM apartment a walking worker needs - see
    desktop_io.platform.win.uielement.com_worker_thread."""
    from desktop_io.platform.win.uielement import com_worker_thread
    return com_worker_thread()
