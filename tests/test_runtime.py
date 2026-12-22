"""Keyhac on desktop-io: the old module names, and the Keymap as the Runtime.

The library's own tests are desktop-io's (crftwr/desktop-io).
"""

import importlib
import pathlib
import sys

import pytest

from desktop_io.runtime import Runtime
from keyhac.core.keymap import Keymap

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: The names the library's modules had in Keyhac before they moved.
ALIASES = [path for path in sorted((ROOT / "keyhac").rglob("*.py"))
           if "sys.modules[__name__] = " in path.read_text(encoding="utf-8")]


def _relative(path: pathlib.Path) -> str:
    return path.relative_to(ROOT).as_posix()


@pytest.mark.parametrize("path", ALIASES, ids=_relative)
def test_the_old_name_is_the_same_module(path):
    """One module under two names. A second copy would have its own classes, so an
    `except StaleElement` from one would miss the other's."""
    parts = path.relative_to(ROOT).with_suffix("").parts
    if parts[2] in ("mac", "win") and \
            parts[2] != {"darwin": "mac", "win32": "win"}.get(sys.platform):
        pytest.skip("the other OS's")
    new = ["desktop_io", *(parts[1:] if parts[1] == "platform" else parts[2:])]
    assert importlib.import_module(".".join(parts)) is \
        importlib.import_module(".".join(new))


def test_there_are_aliases_to_check():
    assert len(ALIASES) > 30


def test_the_library_is_not_in_this_tree():
    """desktop-io is a distribution of its own; Keyhac imports the installed one."""
    import desktop_io
    assert not (ROOT / "desktop_io").exists()
    assert pathlib.Path(desktop_io.__file__).resolve().parents[1] != ROOT


def test_a_keymap_is_the_runtime_the_shared_layers_find(engine):
    fixture = engine(lambda keymap: None)
    assert Runtime.get_instance() is fixture.keymap
    assert Keymap.get_instance() is fixture.keymap
