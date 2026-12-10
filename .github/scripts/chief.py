#!/usr/bin/env python3
"""Admiral Worlock chief of staff CLI (#427): one entry point for the chief scripts.

Usage: python3 .github/scripts/chief.py <subcommand> [args]

Each subcommand keeps the exact CLI surface of the script it replaces: same
arguments, same environment variables, same stdout. Workflows migrate one at a
time, one workflow per PR; a script's old path is deleted in the same PR its
caller migrates. This file puts its own directory at the front of sys.path
before importing the chief/ package, so it runs from any working directory.
"""

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chief import REGISTRY


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        print("subcommands:", ", ".join(sorted(REGISTRY)))
        return 0 if len(argv) >= 2 else 1
    name = argv[1]
    if name not in REGISTRY:
        print(f"unknown subcommand: {name}", file=sys.stderr)
        print("subcommands:", ", ".join(sorted(REGISTRY)), file=sys.stderr)
        return 2
    module, func = REGISTRY[name].rsplit(":", 1)
    sys.argv = [f"chief.py {name}", *argv[2:]]
    return getattr(importlib.import_module(module), func)()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv) or 0)
    except RuntimeError as e:
        print(f"::error::{e}")
        sys.exit(1)
