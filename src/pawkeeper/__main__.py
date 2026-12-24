"""Allow ``python -m pawkeeper`` as an alias for the console script."""

import sys

from pawkeeper.cli import main

if __name__ == "__main__":
    sys.exit(main())
