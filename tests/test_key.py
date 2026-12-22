"""A layout's key names dispatching through the keymap.

Parsing them is desktop-io's to test (its tests/test_key.py)."""

from keyhac.core.vk import WIN_VK


class TestMacISO:
    """The layout the engine picks up from KBGetLayoutType() == 'ISO '.

    That macOS reports the codes this way on ISO hardware is not verified here
    (issue #22).
    """

    def test_remap_of_section_dispatches(self, engine):
        def configure(keymap):
            kt = keymap.define_keytable(focus_path_pattern="*")
            kt["Section"] = "Escape"

        e = engine(configure, platform="mac", layout="iso")
        assert e.down("Section") is True
        assert "D-Escape" in e.sent_names()


class TestParseWinJIS:
    """The layout the engine picks up from GetKeyboardType(0) == 7.

    The vk numbers themselves are pinned against Microsoft's kbd106.dll in
    desktop-io's tests/test_win_layout.py; these check that a JIS config
    dispatches through the engine.
    """

    def test_remap_of_a_jis_key_dispatches(self, engine):
        """A JIS config end to end: the engine resolves the name, matches the
        incoming vk and sends the replacement."""
        def configure(keymap):
            kt = keymap.define_keytable(focus_path_pattern="*")
            kt["Ctrl-Atmark"] = "Escape"

        e = engine(configure, platform="windows", layout="jis")
        assert e.vk("Atmark") == WIN_VK["OEM_3"]
        e.down("LCtrl")
        e.hook.clear()
        assert e.down("Atmark") is True
        assert "D-Escape" in e.sent_names()

    def test_the_same_config_hits_a_different_vk_on_ansi(self, engine):
        """The layout genuinely changes dispatch: Atmark is Shift-2 on ANSI,
        so the key that carries it on a JIS board must not trigger there."""
        def configure(keymap):
            kt = keymap.define_keytable(focus_path_pattern="*")
            kt["Ctrl-Atmark"] = "Escape"

        e = engine(configure, platform="windows", layout="ansi")
        assert e.vk("Atmark") == WIN_VK["KEY_2"]
        e.down("LCtrl")
        e.hook.clear()
        assert e.hook.key(WIN_VK["OEM_3"], True) is False
        assert "D-Escape" not in e.sent_names()
