from __future__ import annotations

import json
import sys

from harbor.core.errors import HarborError
from harbor.core.settings import Settings
from harbor.web.catalog import Catalog


def main() -> int:
    """`python -m harbor.web.catalog`: sync the app stores. Run by harbor-catalog.timer as the harbor user."""
    try:
        repos = Catalog(Settings.load().catalog).sync()
    except HarborError as error:
        print(f"error ({error.code}): {error.message}", file=sys.stderr)
        return 1
    print(json.dumps(repos, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
