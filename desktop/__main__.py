"""
desktop/__main__.py
~~~~~~~~~~~~~~~~~~~
Module entrypoint enabling `python -m desktop` desktop window startup (`0.7.7`).
"""

from __future__ import annotations

from desktop.launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
