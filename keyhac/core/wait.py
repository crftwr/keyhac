"""`desktop_io.wait`, under the name it had here before it moved."""

import sys

from desktop_io import wait

sys.modules[__name__] = wait
