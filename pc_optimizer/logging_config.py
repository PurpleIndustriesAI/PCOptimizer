"""Persistent, bounded diagnostics for desktop and headless optimizer runs."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import store


def configure_logging() -> Path:
    """Install one rotating optimizer log and return its path."""
    log_dir = store.DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "optimizer.log"
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(getattr(handler, "baseFilename", "")) == path:
            root.setLevel(logging.INFO)
            return path
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger(__name__).info("Diagnostic logging initialized: %s", path)
    return path
