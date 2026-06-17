#!/usr/bin/env python3
"""flooz — a Modal cold-start characterization harness.

The real entrypoint is the phase runner CLI. This shim just points there.
"""

from loguru import logger


def main() -> None:
    logger.info("flooz — Modal cold-start characterization harness")
    logger.info("Run a phase with: uv run python scripts/run.py --help")


if __name__ == "__main__":  # pragma: no cover
    main()


