"""What the parts of the `lead-radar` command share: settings with logging set up, argument
types, and how a command says it cannot go on."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import get_args

from lead_radar.config import ModelKind, Settings, load_settings

MODELS: tuple[str, ...] = get_args(ModelKind)


def command_settings() -> Settings:
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if settings.log_level != "DEBUG":
        # httpx logs every request at INFO, which buries a command's own output.
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
    return settings


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def fail(problem: str) -> int:
    """Say why the command stops, on standard error; the exit status."""
    print(f"lead-radar: {problem}", file=sys.stderr)
    return 1
