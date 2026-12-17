"""Runtime: the desktop services without a keymap."""

import ast
import pathlib
import threading

import pytest

from keyhac.core import act, fill
from keyhac.core.action import InputText, ThreadedAction
from keyhac.core.keymap import Keymap
from keyhac.core.runtime import Runtime
from keyhac.core.vk import get_key_names
from keyhac.core.wait import evaluate_on_main_thread
from keyhac.platform.fake import FakeFocusProvider, FakeInputHook

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: What an application without key tables uses, as paths under keyhac/.
SHARED = [
    *(f"core/{name}.py" for name in (
        "runtime", "input", "key", "vk", "const", "focus", "uitree", "ui", "act",
        "fill", "wait", "action", "capture", "anchor", "log", "api_marks")),
    "platform/__init__.py", "platform/base.py", "platform/fake.py",
    *(f"platform/{os_name}/{name}.py" for os_name in ("mac", "win") for name in (
        "hook", "focus", "uielement", "window", "clipboard", "ime", "apps", "loop",
        "diagnostics")),
    "platform/win/startmenu.py",
]

#: Keyhac's own actions, which are nothing without its replay buffer.
KEYMAP_ACTIONS = {"StartRecordingKeys", "StopRecordingKeys", "ToggleRecordingKeys",
                  "PlaybackRecordedKeys"}


def _imports(path: pathlib.Path) -> set[str]:
    """Every module `path` imports, inside functions too."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if path.name == "action.py":
        tree.body = [node for node in tree.body
                     if getattr(node, "name", None) not in KEYMAP_ACTIONS]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: resolve relative imports here first"
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


@pytest.mark.parametrize("relative", SHARED)
def test_a_shared_module_imports_only_shared_modules(relative):
    """One import of keymap, config or the chooser's sources, even inside a
    function, makes the layer unusable without Keyhac."""
    shared = {str(pathlib.PurePosixPath("keyhac") / path) for path in SHARED}
    for name in _imports(ROOT / "keyhac" / relative):
        if not name.startswith("keyhac."):
            continue
        module = name.replace(".", "/") + ".py"
        if (ROOT / module).exists():
            assert module in shared, f"{relative} imports {name}"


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
