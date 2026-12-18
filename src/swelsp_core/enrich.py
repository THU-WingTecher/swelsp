"""Compatibility alias for grep hooks, including benchmark instrumentation."""
import sys
from swelsp_core.hooks import grep as _implementation

sys.modules[__name__] = _implementation
