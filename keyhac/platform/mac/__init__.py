"""macOS: `desktop_io.platform.mac`, plus Keyhac's single-instance guard."""

from desktop_io.platform.mac import (
    accessibility_settings_path, check_accessibility, create_platform,
)


def acquire_instance_lock():
    from keyhac.platform.mac.instance import acquire_instance_lock
    return acquire_instance_lock()


def notify_already_running():
    from keyhac.platform.mac.instance import notify_already_running
    notify_already_running()
