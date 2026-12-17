"""`desktop_io.runtime`, under the name it had here before it moved."""

import sys

from desktop_io import runtime

sys.modules[__name__] = runtime
