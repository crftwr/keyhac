"""`desktop_io.platform.win.window`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import window

sys.modules[__name__] = window
