"""`desktop_io.platform.mac.loop`, under the name it had here before it moved."""

import sys

from desktop_io.platform.mac import loop

sys.modules[__name__] = loop
