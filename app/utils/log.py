import logging
import os
import sys

_configured = False


def setup_logging() -> None:
    """Configure process-wide stderr logging once (safe for journald & MCP)."""
    global _configured
    if _configured:
        return

    level_name = os.environ.get("MUSIC_DASHBOARD_LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)

    root_logger = logging.getLogger("music_dashboard")
    root_logger.setLevel(level)
    if not root_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s")
        )
        root_logger.addHandler(handler)
    root_logger.propagate = False
    _configured = True


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    return logging.getLogger(f"music_dashboard.{name}")
