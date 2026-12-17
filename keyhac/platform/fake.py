"""`desktop_io.platform.fake`, under the name it had here before it moved."""

import sys

from desktop_io.platform import fake

sys.modules[__name__] = fake
