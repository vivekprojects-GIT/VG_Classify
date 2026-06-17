"""Structured JSON logging with a per-request id.

JSON (not plain text) so CloudWatch Logs Insights can query by field —
`filter level="ERROR"`, `stats count() by request_id`, etc. Lambda ships
stdout to CloudWatch automatically, so nothing else is needed to see logs.

The request id is a contextvar so every line emitted while handling a request
carries it — including from service code that never sees the request. Clients
may supply X-Request-Id (<=64 chars) to thread external tracing through.
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import uuid
from datetime import datetime, timezone

from settings import get_settings

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "request_id": getattr(record, "request_id", "-"),
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload)


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def setup_logging() -> None:
    root = logging.getLogger()
    fmt = _JsonFormatter()
    if root.handlers:  # Lambda runtime pre-installs a handler — reuse it
        for h in root.handlers:
            h.setFormatter(fmt)
            h.addFilter(_RequestIdFilter())
        root.setLevel(get_settings().log_level)
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(fmt)
    handler.addFilter(_RequestIdFilter())
    root.addHandler(handler)
    root.setLevel(get_settings().log_level)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]
