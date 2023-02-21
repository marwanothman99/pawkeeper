"""Allow ``python -m vetora`` as an alias for the console script."""

import sys

from vetora.cli import main

if __name__ == "__main__":
    sys.exit(main())
