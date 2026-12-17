"""`desktop_io.platform.win.ime`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import ime

sys.modules[__name__] = ime
