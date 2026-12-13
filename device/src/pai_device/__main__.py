"""``python -m pai_device``: runs the device agent / CLI entry point."""

from ._entry import main

if __name__ == "__main__":
    raise SystemExit(main())
