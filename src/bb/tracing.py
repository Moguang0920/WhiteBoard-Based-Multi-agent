from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .ids import new_id

_current_span: ContextVar[str | None] = ContextVar("bb_current_span", default=None)


class Tracer:
    def __init__(self, path: Path | str, run_id: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self._lock = threading.Lock()

    @contextmanager
    def span(self, name: str, **attrs: Any) -> Iterator[str]:
        span_id = new_id("span_")
        parent_id = _current_span.get()
        token = _current_span.set(span_id)
        started = time.perf_counter()
        status = "ok"
        error: str | None = None
        try:
            yield span_id
        except BaseException as exc:
            status = "error"
            error = repr(exc)[:500]
            raise
        finally:
            _current_span.reset(token)
            record = {
                "run_id": self.run_id,
                "span_id": span_id,
                "parent_id": parent_id,
                "name": name,
                "status": status,
                "error": error,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "started_at": datetime.now(UTC).isoformat(),
                "attributes": _jsonable(attrs),
            }
            self._write(record)

    def event(self, name: str, **attrs: Any) -> None:
        record = {
            "run_id": self.run_id,
            "span_id": new_id("evt_"),
            "parent_id": _current_span.get(),
            "name": name,
            "status": "ok",
            "error": None,
            "duration_ms": 0.0,
            "started_at": datetime.now(UTC).isoformat(),
            "attributes": _jsonable(attrs),
        }
        self._write(record)

    def _write(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and len(value) > 4000:
            return value[:4000] + "...[truncated]"
        return value
    text = repr(value)
    return text[:2000] + "...[truncated]" if len(text) > 2000 else text


def read_trace(path: Path | str) -> list[dict]:
    spans: list[dict] = []
    p = Path(path)
    if not p.exists():
        return spans
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    spans.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return spans


def render_trace(spans: list[dict]) -> str:
    by_parent: dict[str | None, list[dict]] = {}
    for span in spans:
        by_parent.setdefault(span.get("parent_id"), []).append(span)
    lines: list[str] = []

    def walk(parent: str | None, depth: int) -> None:
        for span in by_parent.get(parent, []):
            mark = "!" if span.get("status") == "error" else "-"
            attrs = span.get("attributes") or {}
            interesting = {
                k: v
                for k, v in attrs.items()
                if k
                in (
                    "agent",
                    "artifact_type",
                    "server",
                    "tool",
                    "model",
                    "step",
                    "trigger_count",
                    "prompt_tokens",
                    "completion_tokens",
                )
            }
            suffix = f" {interesting}" if interesting else ""
            lines.append(f"{'  ' * depth}{mark} {span.get('name')} {span.get('duration_ms')}ms{suffix}")
            if span.get("error"):
                lines.append(f"{'  ' * depth}  error: {span['error']}")
            walk(span.get("span_id"), depth + 1)

    walk(None, 0)
    return "\n".join(lines)