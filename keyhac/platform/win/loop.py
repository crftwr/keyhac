"""`desktop_io.platform.win.loop`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import loop

sys.modules[__name__] = loop
