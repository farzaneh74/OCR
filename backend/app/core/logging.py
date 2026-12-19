"""
Logging configuration.

In development:  human-readable colored output
In production:   JSON lines (compatible with log aggregators like Loki / CloudWatch)
"""
import json
import logging
import sys
from datetime import datetime, timezone
from app.core.config import get_settings

settings = get_settings()


class _JsonFormatter(logging.Formatter):
    """Emit one real JSON object per line.

    The previous format string was `'"msg":%(message)r'` — %r is repr(), which
    produces Python single-quoted strings, so nothing it emitted was valid JSON
    and Loki rejected every line. Any message containing a quote or an
    apostrophe (Persian error text, filenames) broke it further. The timestamp
    was also %H:%M:%S with no date, which is unusable across a multi-day import.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "name": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key in ("request_id", "revision_id", "document_id", "batch_id"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        # ensure_ascii=False: Persian log messages must stay readable rather
        # than becoming \uXXXX escapes in the aggregator.
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging() -> None:
    level = logging.DEBUG if settings.app_env == "development" else logging.INFO

    # Root handler — writes to stdout
    handler = logging.StreamHandler(sys.stdout)

    if settings.app_env == "production":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(
            "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
            datefmt="%H:%M:%S",
        ))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Quieten noisy third-party loggers
    for noisy in ("sqlalchemy.engine", "urllib3", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
