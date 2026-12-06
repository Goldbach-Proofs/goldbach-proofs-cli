#!/usr/bin/env python3
"""Goldbach CLI standalone entrypoint — zero external dependencies, zero install required.

Run directly from any working directory:
    python /path/to/goldbach-proofs-cli/goldbach_cli.py --help
"""

from goldbach_cli.entrypoint import run

if __name__ == "__main__":
    run()
