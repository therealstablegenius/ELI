"""Minimal stdlib structured JSON logger for ELI (quiet by default).

Controlled by the ``ELI_LOG`` environment variable:
- unset / empty / ``quiet`` / ``off`` / ``none`` / ``0``: emit nothing (default)
- ``error``: emit error events only
- ``warn`` / ``warning``: emit warning and error events
- ``info``: emit info, warning, and error events
- ``debug``: emit all events

Each emitted line is one compact JSON object on stderr (or an explicit stream)
containing ``ts``, ``level``, ``event``, ``tenant``, ``project``, ``revision``,
``op_id``, and ``duration_ms`` (plus optional ``error`` and redacted extra fields).
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import sys
import time
from typing import Any, Iterator, TextIO

LEVEL_VALUES: dict[str, int] = {
    "debug": 10,
    "info": 20,
    "warn": 30,
    "warning": 30,
    "error": 40,
    "quiet": 100,
    "off": 100,
    "none": 100,
    "0": 100,
}

_CANONICAL_LEVEL: dict[int, str] = {
    10: "debug",
    20: "info",
    30: "warning",
    40: "error",
    100: "quiet",
}

_SECRET_KEY_FRAGMENTS = (
    "secret",
    "token",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "webhook",
    "private_key",
)


def current_level() -> str:
    """Return the active log level name resolved from ``ELI_LOG``."""
    raw = (os.environ.get("ELI_LOG") or "").strip().lower()
    if not raw:
        return "quiet"
    numeric = LEVEL_VALUES.get(raw, 100)
    return _CANONICAL_LEVEL[numeric]


def _threshold() -> int:
    raw = (os.environ.get("ELI_LOG") or "").strip().lower()
    if not raw:
        return 100
    return LEVEL_VALUES.get(raw, 100)


def _sanitize_key(key: str, value: Any) -> Any:
    lower = key.lower()
    if any(frag in lower for frag in _SECRET_KEY_FRAGMENTS):
        return "[REDACTED]" if value else None
    return value


def log_event(
    event: str,
    *,
    level: str = "info",
    tenant: str | None = None,
    project: str | None = None,
    revision: int | str | None = None,
    op_id: str | None = None,
    duration_ms: float | int | None = None,
    error: str | None = None,
    stream: TextIO | None = None,
    **extra: Any,
) -> dict[str, Any] | None:
    """Emit one structured JSON log line if ``level`` meets ``ELI_LOG``.

    Returns the emitted record dict, or ``None`` when suppressed by ``ELI_LOG``.
    Never raises into callers on I/O or serialization errors.
    """
    lvl_num = LEVEL_VALUES.get(level.strip().lower(), 20)
    if lvl_num < _threshold() or lvl_num >= 100:
        return None

    record: dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "level": _CANONICAL_LEVEL.get(lvl_num, "info"),
        "event": str(event),
        "tenant": tenant,
        "project": project,
        "revision": revision,
        "op_id": op_id,
        "duration_ms": round(duration_ms, 3) if isinstance(duration_ms, float) else duration_ms,
    }
    if error is not None:
        record["error"] = str(error)
    for k, v in extra.items():
        if k not in record:
            record[k] = _sanitize_key(k, v)

    target = stream if stream is not None else sys.stderr
    try:
        line = json.dumps(record, separators=(",", ":"), sort_keys=True, default=str)
        target.write(line + "\n")
        target.flush()
    except Exception:
        pass
    return record


def debug(event: str, **kwargs: Any) -> dict[str, Any] | None:
    return log_event(event, level="debug", **kwargs)


def info(event: str, **kwargs: Any) -> dict[str, Any] | None:
    return log_event(event, level="info", **kwargs)


def warning(event: str, **kwargs: Any) -> dict[str, Any] | None:
    return log_event(event, level="warning", **kwargs)


def error(event: str, **kwargs: Any) -> dict[str, Any] | None:
    return log_event(event, level="error", **kwargs)


@contextmanager
def timed_event(
    event: str,
    *,
    level: str = "info",
    tenant: str | None = None,
    project: str | None = None,
    revision: int | str | None = None,
    op_id: str | None = None,
    stream: TextIO | None = None,
    **extra: Any,
) -> Iterator[dict[str, Any]]:
    """Measure ``duration_ms`` for a block and emit one structured JSON event on exit.

    Callers may mutate the yielded context dict (e.g. ``ctx["revision"] = 3``)
    before exit. Exceptions are logged at ``error`` level and re-raised.
    """
    ctx: dict[str, Any] = {
        "tenant": tenant,
        "project": project,
        "revision": revision,
        "op_id": op_id,
        **extra,
    }
    start = time.monotonic()
    try:
        yield ctx
    except Exception as exc:
        elapsed_ms = (time.monotonic() - start) * 1000.0
        log_event(
            event,
            level="error",
            duration_ms=elapsed_ms,
            error=f"{exc.__class__.__name__}: {exc}",
            stream=stream,
            **ctx,
        )
        raise
    else:
        elapsed_ms = (time.monotonic() - start) * 1000.0
        log_event(
            event,
            level=level,
            duration_ms=elapsed_ms,
            stream=stream,
            **ctx,
        )
