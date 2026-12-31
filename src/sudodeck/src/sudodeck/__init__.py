"""sudodeck — SudoRev deck generator CLI (thin wrapper around docker-compose toolchain)."""

import os

__version__ = "0.1.0"

# A setting still set under its old name counts, unless the new one is set too.
for _old in [name for name in os.environ if name.startswith("EBDECK_")]:
    os.environ.setdefault("SUDODECK_" + _old.removeprefix("EBDECK_"), os.environ[_old])
