"""The platform layer, which is `desktop_io.platform`, plus the few things that
are only Keyhac's: the single-instance guard and the Keyhac 1.x migration."""

from desktop_io.platform import (
    native_memory_categories, native_memory_report, native_sampler,
    process_memory, worker_thread_context,
)
