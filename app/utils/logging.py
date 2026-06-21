import logging
from typing import Any

from app.config import settings
from app.utils.sanitization import sanitize_for_log


def configure_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def safe_extra(data: dict[str, Any] | None) -> dict[str, Any]:
    return {"extra": sanitize_for_log(data or {})}
