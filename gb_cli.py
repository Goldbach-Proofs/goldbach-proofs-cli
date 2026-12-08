#!/usr/bin/env python3
"""Goldbach v3 Control-Plane CLI standalone entrypoint (drop-in replacement for gb.py).

Run directly from any working directory:
    python /path/to/goldbach-proofs-cli/gb_cli.py --help
Or via the unified CLI:
    python /path/to/goldbach-proofs-cli/goldbach_cli.py v3 --help
"""

from goldbach_cli.v3_control import main

if __name__ == "__main__":
    main()
