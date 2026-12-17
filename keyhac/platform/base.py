"""`desktop_io.platform.base`, under the name it had here before it moved."""

import sys

from desktop_io.platform import base

sys.modules[__name__] = base
