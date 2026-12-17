"""`desktop_io.platform.win.diagnostics`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import diagnostics

sys.modules[__name__] = diagnostics
