"""`desktop_io.capture`, under the name it had here before it moved."""

import sys

from desktop_io import capture

sys.modules[__name__] = capture
