"""`desktop_io.input`, under the name it had here before it moved."""

import sys

from desktop_io import input

sys.modules[__name__] = input
