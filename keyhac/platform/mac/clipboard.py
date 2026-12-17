"""`desktop_io.platform.mac.clipboard`, under the name it had here before it moved."""

import sys

from desktop_io.platform.mac import clipboard

sys.modules[__name__] = clipboard
