"""Windows: `desktop_io.platform.win`, plus Keyhac's single-instance guard and
the Keyhac 1.x migration."""

from desktop_io.platform.win import create_platform, worker_thread_context


def acquire_instance_lock():
    from keyhac.platform.win.instance import acquire_instance_lock
    return acquire_instance_lock()


def notify_already_running():
    from keyhac.platform.win.instance import notify_already_running
    notify_already_running()


def offer_config_migration(target_config_path):
    from keyhac.platform.win.migrate import offer_config_migration
    return offer_config_migration(target_config_path)
