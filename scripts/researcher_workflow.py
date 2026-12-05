#!/usr/bin/env python3
"""Compatibility entry point for the installed researcher workflow."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tmem_align.researcher import main

if __name__ == "__main__":
    raise SystemExit(main())
