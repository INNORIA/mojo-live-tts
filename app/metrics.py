"""Tiny in-process Prometheus metrics renderer (no external dependency)."""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any


def _escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(labels: dict[str, Any] | None) -> str:
    if not labels:
        return ""
    parts = [f'{key}="{_escape(val)}"' for key, val in sorted(labels.items())]
    return "{" + ",".join(parts) + "}"


class Metrics:
    """Thread/async-safe counters rendered as Prometheus text exposition format.

    Gauges that need DB/catalog lookups are supplied at render time by the
    caller (see :func:`render_metrics` in ``app.main``).
    """

    HELP = {
        "mojo_tts_requests_total": "Finished TTS requests by outcome, mode and format.",
        "mojo_tts_processing_ms_sum": "Sum of engine processing milliseconds for finished TTS requests.",
        "mojo_tts_queue_ms_sum": "Sum of engine queue milliseconds for finished TTS requests.",
        "mojo_tts_characters_total": "Characters sent to the engine in finished TTS requests.",
        "mojo_tts_audio_seconds_total": "Generated audio seconds in finished TTS requests.",
        "mojo_tts_errors_total": "TTS failures by error code.",
        "mojo_http_exceptions_total": "Unhandled exceptions caught by the request middleware.",
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[tuple[tuple[str, str], ...], float]] = defaultdict(dict)

    def inc(self, name: str, amount: float = 1.0, **labels: Any) -> None:
        key = tuple(sorted((str(k), str(v)) for k, v in labels.items()))
        with self._lock:
            bucket = self._counters[name]
            bucket[key] = bucket.get(key, 0.0) + float(amount)

    def value(self, name: str, **labels: Any) -> float:
        key = tuple(sorted((str(k), str(v)) for k, v in labels.items()))
        with self._lock:
            return self._counters.get(name, {}).get(key, 0.0)

    def render(self, gauges: list[str] | None = None) -> str:
        lines: list[str] = []
        with self._lock:
            snapshot = {name: dict(bucket) for name, bucket in self._counters.items()}
        for name in sorted(snapshot):
            help_text = self.HELP.get(name)
            if help_text:
                lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} counter")
            for key, value in sorted(snapshot[name].items()):
                label_str = "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in key) + "}" if key else ""
                lines.append(f"{name}{label_str} {value:g}")
        if gauges:
            lines.extend(gauges)
        return "\n".join(lines) + "\n"
