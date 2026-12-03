"""Starts Second Wind and connects its parts."""

from second_wind import __version__


def main() -> int:
    """Print the version and exit. The app itself does not exist yet."""
    print(f"second-wind {__version__}")
    return 0
