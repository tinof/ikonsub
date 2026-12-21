from importlib.metadata import PackageNotFoundError, version

PACKAGE_NAME = "ikonsub"
UNKNOWN_VERSION = "0.0.0+unknown"


def _package_version() -> str:
    """Return the installed package version, or a non-release marker"""
    try:
        return version(PACKAGE_NAME)
    except PackageNotFoundError:
        return UNKNOWN_VERSION


__version__ = _package_version()
