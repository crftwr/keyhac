"""The library's loggers, hung under whichever name the application gives them."""

import logging

_root = "desktop_io"
_handed_out = False


def set_root(name: str) -> None:
    """Put the library's loggers under the application's own logger, so its
    handler, level and formatting apply to them.

    Raises:
        RuntimeError: A logger was already handed out under another name. Call
            this before importing anything else from `desktop_io`.
    """
    global _root
    if name == _root:
        return
    if _handed_out:
        raise RuntimeError(f"desktop_io already logs under {_root!r}")
    _root = name


def root_name() -> str:
    """The name the library's loggers are under."""
    return _root


def getLogger(name: str) -> logging.Logger:
    """The library's logger called `name`."""
    global _handed_out
    _handed_out = True
    return logging.getLogger(_root).getChild(name)
