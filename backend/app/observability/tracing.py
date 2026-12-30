import contextvars
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from app.models.llm import redact_secrets

_CORRELATION_ID: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="")


def get_correlation_id() -> str:
    return _CORRELATION_ID.get()


def set_correlation_id(value: str | None = None) -> str:
    cid = (value or "").strip() or str(uuid.uuid4())
    _CORRELATION_ID.set(cid)
    return cid


class RedactingJsonFormatter(logging.Formatter):
    """Structured JSON log formatter that attaches correlation IDs and redacts secrets."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self._secrets = secrets or []

    def format(self, record: logging.LogRecord) -> str:
        message = redact_secrets(record.getMessage(), self._secrets)
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        cid = get_correlation_id()
        if cid:
            payload["correlation_id"] = cid
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info), self._secrets)
        return json.dumps(payload)
