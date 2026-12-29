"""photo_engine — headless portrait retouch / grading engine for external AI agents."""
import sys as _sys

# Must be set as early as possible: external skill/P5 sources are imported read-only and
# must never receive __pycache__/*.pyc artifacts.
_sys.dont_write_bytecode = True

from .version import __version__  # noqa: E402

__all__ = ["__version__"]
