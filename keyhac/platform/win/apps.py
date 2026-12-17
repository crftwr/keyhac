"""`desktop_io.platform.win.apps`, under the name it had here before it moved."""

import sys

from desktop_io.platform.win import apps

sys.modules[__name__] = apps
