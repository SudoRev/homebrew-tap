"""SudoRev Google Docs CLI — agent-first Google Docs interface."""

import os

__version__ = "0.1.0"

# A setting still set under its old name counts, unless the new one is set too.
for _old in [name for name in os.environ if name.startswith("EBDOCS_")]:
    os.environ.setdefault("SUDODOCS_" + _old.removeprefix("EBDOCS_"), os.environ[_old])
