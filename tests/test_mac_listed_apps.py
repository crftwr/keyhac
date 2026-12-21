"""Which processes' windows MacWindowProvider.list_windows lists, and under
which name: every regular application, and a process without a Dock icon
while it has a window on the screen, as Steam Helper draws Steam's."""

import sys
import types

import pytest

if sys.platform != "darwin":
    pytest.skip("macOS-only platform layer", allow_module_level=True)

from desktop_io.platform.mac.window import listed_applications  # noqa: E402

STEAM = "/Users/me/Library/Application Support/Steam/Steam.AppBundle/Steam"


def app(pid, name, policy, path=None):
    url = types.SimpleNamespace(path=lambda: path) if path else None
    return types.SimpleNamespace(processIdentifier=lambda: pid, localizedName=lambda: name,
                                 activationPolicy=lambda: policy, bundleURL=lambda: url)


def test_a_helper_with_a_window_on_the_screen_is_listed_as_its_application():
    apps = [app(10, "Steam", 0, STEAM),
            app(11, "Steam Helper", 1, STEAM + "/Contents/Frameworks/Steam Helper.app")]
    assert listed_applications(apps, lambda: {11}) == [(10, "Steam", None), (11, "Steam", 10)]


def test_a_helper_with_no_window_on_the_screen_is_not_asked():
    apps = [app(10, "Finder", 0, "/System/Library/CoreServices/Finder.app"),
            app(20, "Menu Thing", 1, "/Applications/Menu Thing.app")]
    assert listed_applications(apps, lambda: set()) == [(10, "Finder", None)]


def test_a_helper_of_no_running_application_keeps_its_own_name():
    apps = [app(20, "Clock", 1, "/Applications/Clock.app")]
    assert listed_applications(apps, lambda: {20}) == [(20, "Clock", None)]


def test_a_bundle_whose_name_only_begins_the_same_is_not_its_owner():
    apps = [app(10, "Steam", 0, STEAM),
            app(11, "Other", 1, STEAM + "Tools/Other.app")]
    assert listed_applications(apps, lambda: {11}) == [(10, "Steam", None), (11, "Other", None)]


def test_the_screen_is_asked_only_when_a_helper_runs():
    asked = []
    apps = [app(10, "Finder", 0, "/System/Library/CoreServices/Finder.app"),
            app(30, "Daemon", 2)]
    listed_applications(apps, lambda: asked.append(1) or set())
    assert asked == []
