"""lead-radar: finds professional-services firms worth contacting for an AI automation agency."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("lead-radar")
except PackageNotFoundError:  # running from a checkout that was not installed
    __version__ = "0.0.0"

__all__ = ["__version__"]
