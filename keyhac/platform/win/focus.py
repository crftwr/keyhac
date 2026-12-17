"""`desktop_io.platform.win.focus`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import focus

sys.modules[__name__] = focus
