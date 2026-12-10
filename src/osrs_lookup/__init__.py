"""osrs-lookup: a cached, rate-limited lookup gateway for OSRS data."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("osrs-lookup")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"

__all__ = ["__version__"]
