"""Allow `python -m goldbach_cli ...` execution."""

from .entrypoint import run

if __name__ == "__main__":
    run()
