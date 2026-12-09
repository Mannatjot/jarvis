"""Logging: a rotating file in data/logs (1 MB x 5) plus optional console output."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(log_dir: Path, *, console: bool = False, level: int = logging.INFO) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "jarvis.log"
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):          # calling twice must not duplicate lines
        root.removeHandler(h)
    fh = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(fh)
    if console:
        ch = logging.StreamHandler()
        ch.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        ch.setLevel(logging.WARNING)
        root.addHandler(ch)
    logging.getLogger("httpx").setLevel(logging.WARNING)   # one line per request is noise
    return log_file
