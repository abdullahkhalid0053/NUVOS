"""Rotating file + console logging setup for NUVOS."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys


def setup_logging(logs_dir: Path, level: str = "INFO") -> logging.Logger:
    """Configure root logger with rotating file and console handlers."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "nuvos.log"

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger("nuvos")
    root_logger.setLevel(numeric_level)

    if root_logger.handlers:
        return root_logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    if sys.stderr is not None and getattr(sys.stderr, "name", "") != os.devnull:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)
    root_logger.propagate = False
    return root_logger
