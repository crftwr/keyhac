"""`desktop_io.platform.win.clipboard`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import clipboard

sys.modules[__name__] = clipboard
