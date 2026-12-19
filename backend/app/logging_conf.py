import logging
import sys

import structlog

from app.config import settings

# PHI fields that must never reach a log line, wherever they appear in an
# event dict (demographics, raw payloads, contact info).
_PHI_KEYS = {
    "first_name",
    "last_name",
    "phone",
    "birth_year",
    "deceased_date",
    "raw",
    "address",
    "dob",
    "note",
}


def _redact_phi(_logger, _method_name, event_dict):
    for key in list(event_dict.keys()):
        if key.lower() in _PHI_KEYS:
            event_dict[key] = "[REDACTED]"
    return event_dict


def configure_logging() -> None:
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_phi,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "app"):
    return structlog.get_logger(name)
