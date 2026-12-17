"""desktop_io: the desktop services without a keymap, and without Keyhac."""

import ast
import importlib
import pathlib
import subprocess
import sys
import threading

import pytest

from desktop_io import act, fill
from desktop_io.action import InputText, ThreadedAction
from desktop_io.platform.fake import FakeFocusProvider, FakeInputHook
from desktop_io.runtime import Runtime
from desktop_io.vk import get_key_names
from desktop_io.wait import evaluate_on_main_thread
from keyhac.core.keymap import Keymap

ROOT = pathlib.Path(__file__).resolve().parents[1]
LIBRARY = sorted((ROOT / "desktop_io").rglob("*.py"))

#: The names the library's modules had in Keyhac before they moved.
ALIASES = [path for path in sorted((ROOT / "keyhac").rglob("*.py"))
           if "sys.modules[__name__] = " in path.read_text(encoding="utf-8")]


def _relative(path: pathlib.Path) -> str:
    return path.relative_to(ROOT).as_posix()


@pytest.mark.parametrize("path", LIBRARY, ids=_relative)
def test_the_library_imports_nothing_of_keyhac(path):
    """Not inside a function either: that would fail only when it is called, in
    an application that has no Keyhac."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "absolute imports, so that this can read them"
            names = [node.module]
        for name in names:
            assert name.partition(".")[0] not in ("keyhac", "puikit"), \
                f"line {node.lineno} imports {name}"


def test_the_library_works_with_keyhac_absent():
    """In a fresh interpreter, where importing keyhac fails."""
    script = """
import sys
sys.modules["keyhac"] = None
from desktop_io import log
log.set_root("another")
from desktop_io import act, fill, ui, wait
from desktop_io.platform.fake import FakeFocusProvider, FakeInputHook
from desktop_io.runtime import Runtime
runtime = Runtime(FakeInputHook("ansi"), FakeFocusProvider(), "mac")
runtime._read_keyboard_layout()
with runtime.get_input_context() as ctx:
    ctx.send_key("Cmd-C")
assert runtime.ui.windows() == []
assert act.logger.name == "another.Act"
try:
    log.set_root("late")
except RuntimeError:
    print(len(runtime._hook.sent))
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True,
                          text=True, cwd=ROOT, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "4"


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


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setattr(Runtime, "_instance", None)
    runtime = Runtime(FakeInputHook("ansi"), FakeFocusProvider(), "windows")
    runtime._read_keyboard_layout()
    return runtime


def _sent(runtime) -> list[str]:
    names = get_key_names()
    return [("D-" if down else "U-") + names.vk_to_str(vk)
            for vk, down, _replay in runtime._hook.sent]


class _Clipboard:
    text = "what the user copied"

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text


def test_the_shared_layers_find_a_bare_runtime(runtime):
    assert Runtime.get_instance() is runtime
    assert not isinstance(runtime, Keymap)
    assert runtime.ui.windows() == []
    assert runtime.get_active_window() is None
    assert runtime.clipboard is None


def test_a_key_expression_goes_out_with_its_modifiers(runtime):
    with runtime.get_input_context() as ctx:
        ctx.send_key("Ctrl-C")
    assert _sent(runtime) == ["D-LCtrl", "D-C", "U-C", "U-LCtrl"]


def test_a_paste_puts_the_clipboard_back(runtime):
    runtime._clipboard_provider = clipboard = _Clipboard()
    seen = []
    assert fill._paste("new", clear=False,
                       confirm=lambda: seen.append(clipboard.text) or True)
    assert seen == ["new"]
    assert clipboard.text == "what the user copied"
    assert "D-V" in _sent(runtime)


def test_an_element_is_clicked(runtime, monkeypatch):
    monkeypatch.setattr(act, "_rect_of", lambda element: (10, 20, 30, 40))
    monkeypatch.setattr(act, "_is_at", lambda element, point: True)
    monkeypatch.setattr(runtime, "cursor_pos", lambda: (0, 0))
    assert act.click(object()).how == "clicked"


def test_work_for_the_loop_goes_through_the_dispatcher(runtime):
    queued = []
    runtime._set_main_thread_dispatcher(queued.append)
    answers = []
    worker = threading.Thread(
        target=lambda: answers.append(evaluate_on_main_thread(lambda: "read")))
    worker.start()
    while not queued and worker.is_alive():
        pass
    queued.pop()()
    worker.join(5)
    assert answers == ["read"]


def test_an_action_runs_and_finishes(runtime):
    done = threading.Event()
    results = []

    class Fetch(ThreadedAction):
        def run(self):
            assert self.ui is runtime.ui
            return "result"

        def finished(self, result):
            results.append(result)
            done.set()

    Fetch()()
    assert done.wait(5)
    assert results == ["result"]
    InputText("x")()


def test_a_keymap_is_the_runtime_the_shared_layers_find(engine):
    fixture = engine(lambda keymap: None)
    assert Runtime.get_instance() is fixture.keymap
    assert Keymap.get_instance() is fixture.keymap
