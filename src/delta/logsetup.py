"""Logging: a rotating file under log_dir plus stderr.

Every record carries the name of the target being processed (or '-'), so
`grep '\\[my-target\\]' logs/delta.log` shows the whole history of one target.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import logging.handlers
import sys
from pathlib import Path

_current_target: contextvars.ContextVar[str] = contextvars.ContextVar("delta_target", default="-")

FILE_FORMAT = "%(asctime)s %(levelname)-7s [%(target)s] %(name)s: %(message)s"
CONSOLE_FORMAT = "%(levelname)-7s [%(target)s] %(message)s"


class _TargetFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.target = _current_target.get()
        return True


@contextlib.contextmanager
def target_context(name: str):
    token = _current_target.set(name)
    try:
        yield
    finally:
        _current_target.reset(token)


def setup_logging(log_dir: Path | None, file_level: str = "INFO", verbose: bool = False,
                  console_level: int | None = None) -> Path | None:
    """Configure the 'delta' logger. Returns the log file path, if any."""
    logger = logging.getLogger("delta")
    logger.handlers.clear()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    target_filter = _TargetFilter()

    if console_level is None:
        console_level = logging.INFO if sys.stderr.isatty() else logging.WARNING
    if verbose:
        console_level = logging.DEBUG
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(console_level)
    console.setFormatter(logging.Formatter(CONSOLE_FORMAT))
    console.addFilter(target_filter)
    logger.addHandler(console)

    log_file = None
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "delta.log"
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
        fh.setLevel(logging.DEBUG if verbose else getattr(logging, file_level))
        fh.setFormatter(logging.Formatter(FILE_FORMAT))
        fh.addFilter(target_filter)
        logger.addHandler(fh)
    return log_file
