"""macOS application control - NSWorkspace / NSRunningApplication."""

import os
import subprocess

import ApplicationServices as AS
import objc
from AppKit import NSApplication, NSRunningApplication
from Foundation import NSFileManager

from desktop_io import log
from desktop_io.platform.base import AppControl
from desktop_io.platform.mac.uielement import AX_MESSAGING_TIMEOUT, UIElement

logger = log.getLogger("MacApps")

#: edit_file's fallback cascade when no editor is configured (the keyhac-mac
#: "Edit config.py" order): first installed one wins.
_EDITOR_FALLBACKS = ("Visual Studio Code", "Xcode", "TextEdit")

#: Where installed applications live.  The earlier folder wins when two hold
#: an application of the same name.
_APP_FOLDERS = ("~/Applications", "/Applications", "/System/Applications",
                "/System/Library/CoreServices/Applications")

#: How many plain folders are followed below one of those: Utilities, a
#: vendor's folder, or `~/Applications/Chrome Apps.localized`.
_APP_FOLDER_DEPTH = 2


def find_app_bundles(folder: str, depth: int = _APP_FOLDER_DEPTH) -> list[str]:
    """The paths of the `.app` bundles in `folder`, without looking inside one."""
    bundles = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.name.endswith(".app"):
                    bundles.append(entry.path)
                elif depth > 0 and entry.is_dir():
                    bundles.extend(find_app_bundles(entry.path, depth - 1))
    except OSError:
        pass  # A folder that is missing or unreadable holds nothing to offer.
    return bundles

# NSApplicationActivateIgnoringOtherApps is deprecated but still the reliable
# way to bring the previously-focused app back before a programmatic paste.
_ACTIVATE_IGNORING_OTHER_APPS = 1 << 1


class MacAppControl(AppControl):

    def activate_pid(self, pid: int) -> bool:
        if pid == os.getpid():
            # Self-activation (the chooser taking keyboard focus). The
            # cooperative route (activateWithOptions:) is ignored on
            # macOS 14+ whenever the caller is not the active app - which is
            # exactly when the chooser needs it - and the AX route below
            # cannot target our own process (the write would be serviced by
            # the very run loop we are blocking). activateIgnoringOtherApps:
            # is the strongest self-activation AppKit offers; if it ever
            # stops being honored, the fallback is keyhac-mac's trick of
            # having LaunchServices activate us via a registered URL scheme.
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            return True
        # Another app (refocus-then-paste): write AXFrontmost on its
        # application element - honored unconditionally for a trusted
        # process, unlike the cooperative request (same reasoning as
        # MacWindow.activate()). Cooperative call kept as fallback.
        element = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetMessagingTimeout(element, AX_MESSAGING_TIMEOUT)
        if AS.AXUIElementSetAttributeValue(element, "AXFrontmost", True) == 0:
            return True
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None:
            return False
        return bool(app.activateWithOptions_(_ACTIVATE_IGNORING_OTHER_APPS))

    def launch(self, app_name: str) -> None:
        subprocess.Popen(["open", "-a", app_name])

    def installed_apps(self) -> list[tuple[str, str]]:
        """Each bundle under the application folders, with the localized name
        Finder shows: "ターミナル" for Terminal.app on a Japanese system."""
        manager = NSFileManager.defaultManager()
        found = {}
        with objc.autorelease_pool():
            for folder in _APP_FOLDERS:
                for path in find_app_bundles(os.path.expanduser(folder)):
                    name = str(manager.displayNameAtPath_(path)).removesuffix(".app")
                    found.setdefault(name.casefold(), (name, path))
        return list(found.values())

    def running_app_element(self, bundle_id: str):
        with objc.autorelease_pool():
            apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
            if not apps:
                return None
            pid = apps[0].processIdentifier()
        element = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetMessagingTimeout(element, AX_MESSAGING_TIMEOUT)
        return pid, UIElement(element)

    def open_url(self, url: str) -> None:
        # No -a: LaunchServices picks the default browser for the scheme.
        try:
            subprocess.Popen(["open", url])
        except OSError as e:
            logger.warning(f"Could not open {url}: {e}")

    def move_to_trash(self, path: str) -> None:
        """NSFileManager's trashItemAtURL: Finder's own Move to Trash, so Put
        Back works.  It fails, rather than deleting, where the volume has no
        Trash."""
        from Foundation import NSURL
        url = NSURL.fileURLWithPath_(os.path.abspath(path))
        ok, _moved, error = NSFileManager.defaultManager() \
            .trashItemAtURL_resultingItemURL_error_(url, None, None)
        if not ok:
            reason = (str(error.localizedDescription()) if error is not None
                      else "the Trash refused it")
            raise OSError(reason)

    def edit_file(self, path: str, editor: str | None = None) -> None:
        """``open -a`` the file in the editor, or in the first installed
        fallback.  Each attempt blocks until LaunchServices accepts or
        refuses it (well under a second) - acceptable for a menu action;
        a config binding that cares should wrap it in a ThreadedAction."""
        candidates = (editor,) if editor else _EDITOR_FALLBACKS
        for app in candidates:
            result = subprocess.run(["open", "-a", app, path],
                                    capture_output=True, text=True)
            if result.returncode == 0:
                return
        logger.warning(
            f"No editor could open {path} (tried "
            f"{', '.join(candidates)}): {result.stderr.strip()}")
