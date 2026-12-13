"""Entry script used by PyInstaller to build the one-file Windows executable."""
import sys

from sfa_macro.app import main

if __name__ == "__main__":
    sys.exit(main())
