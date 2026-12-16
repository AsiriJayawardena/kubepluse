"""Structured JSON logs for kubepulse-core (core-service skill, "Self-observability").

One JSON object per line: ts, level, logger, msg, plus exc_type when an exception is attached. The
traceback is logged only at debug level, because tracebacks can include local values. Code must
never log object specs, prompts, tokens or credential paths (security-privacy skill).

Logging never blocks a caller, the event loop included: records go into a bounded queue and one
writer thread formats and writes them to stderr. When stderr stalls (a container log pipe that is
not drained) and the queue is full, records are dropped and counted
(`kubepulse_core_log_records_dropped_total`) instead of stopping the process.

`httpx` and `httpcore` log at WARNING: at INFO they name every request URL, and the provider's
`baseUrl` is configuration nobody needs in the logs (config.md, `remediation.provider`).
"""

from __future__ import annotations

import copy
import json
import logging
import queue
import sys
import traceback
from datetime import UTC, datetime
from logging.handlers import QueueHandler, QueueListener
from typing import IO, Any, Final

from kubepulse.service.metrics import LOG_DROPPED

QUEUE_SIZE: Final = 10_000
QUIET_LOGGERS: Final = ("httpx", "httpcore")
EXC_TYPE_ATTR: Final = "kubepulse_exc_type"  # the exception class, kept when exc_info is dropped

_listener: QueueListener | None = None


class JsonFormatter(logging.Formatter):
    def __init__(self, *, tracebacks: bool = False) -> None:
        super().__init__()
        self.tracebacks = tracebacks

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            entry["exc_type"] = record.exc_info[0].__name__
            if self.tracebacks:
                entry["traceback"] = self.formatException(record.exc_info)
        elif exc_type_name := record.__dict__.get(EXC_TYPE_ATTR):
            entry["exc_type"] = exc_type_name
            if self.tracebacks and record.exc_text:
                entry["traceback"] = record.exc_text
        return json.dumps(entry, ensure_ascii=False)


class NonBlockingQueueHandler(QueueHandler):
    """Hands records to the writer thread; drops (and counts) them when the queue is full.

    `prepare` keeps the message and the exception class, and the traceback text only when
    `tracebacks` is on; the default would fold the traceback into the message at every level.
    """

    def __init__(self, records: queue.Queue[logging.LogRecord], *, tracebacks: bool) -> None:
        super().__init__(records)
        self.tracebacks = tracebacks

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        prepared = copy.copy(record)
        prepared.msg = record.getMessage()
        prepared.args = None
        prepared.exc_text = None
        if record.exc_info and record.exc_info[0] is not None:
            prepared.__dict__[EXC_TYPE_ATTR] = record.exc_info[0].__name__
            if self.tracebacks:
                prepared.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip()
        prepared.exc_info = None
        prepared.stack_info = None
        return prepared

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            LOG_DROPPED.inc()


def configure(level: str = "info", *, stream: IO[str] | None = None) -> None:
    global _listener
    numeric = getattr(logging, level.upper(), logging.INFO)
    tracebacks = numeric <= logging.DEBUG
    output = logging.StreamHandler(stream if stream is not None else sys.stderr)
    output.setFormatter(JsonFormatter(tracebacks=tracebacks))
    records: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=QUEUE_SIZE)
    if _listener is not None:
        _listener.stop()
    _listener = QueueListener(records, output)
    _listener.start()
    root = logging.getLogger()
    root.handlers[:] = [NonBlockingQueueHandler(records, tracebacks=tracebacks)]
    root.setLevel(numeric)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers[:] = []
        logger.propagate = True
    # Access logs carry query strings; keep them off unless debugging.
    logging.getLogger("uvicorn.access").setLevel(
        logging.DEBUG if numeric <= logging.DEBUG else logging.WARNING
    )
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def shutdown() -> None:
    """Flush and stop the writer thread, and detach the queue handler from the root logger
    (process exit, or a refused start-up), so nothing is queued for a writer that is gone."""
    global _listener
    root = logging.getLogger()
    root.handlers[:] = [h for h in root.handlers if not isinstance(h, NonBlockingQueueHandler)]
    if _listener is not None:
        _listener.stop()
        _listener = None
