"""`desktop_io.platform.win.hook`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import hook

sys.modules[__name__] = hook
