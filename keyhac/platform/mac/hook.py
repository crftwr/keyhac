"""`desktop_io.platform.mac.hook`, under the name it had here before it moved."""

import sys

from desktop_io.platform.mac import hook

sys.modules[__name__] = hook
