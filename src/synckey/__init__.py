"""synckey: merge every AI provider key behind one unified API key."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("synckey")
except PackageNotFoundError:
    __version__ = "0+unknown"  # Running directly from an uninstalled source tree.
