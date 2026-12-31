"""SudoRev Shopify CLI — agent-first Shopify Admin API interface."""

import os

__version__ = "0.1.0"

# A setting still set under its old name counts, unless the new one is set too.
for _old in [name for name in os.environ if name.startswith("EBSHOP_")]:
    os.environ.setdefault("SUDOSHOP_" + _old.removeprefix("EBSHOP_"), os.environ[_old])
