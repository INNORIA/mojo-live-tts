"""Engine abstraction: real OmniVoice (fork serving wrapper) and deterministic fake."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

from app.timeutil import iso_utc, utcnow

logger = logging.getLogger("mojo.engine")


class EngineError(RuntimeError):
    """Base class for engine lifecycle / inference failures."""


class EngineUnavailableError(EngineError):
    """The model could not be loaded."""


class EngineTimeoutError(EngineError):
    """The request waited too long in the engine queue / loading."""


@dataclass
class FakeSynthesisResult:
    waveform: np.ndarray
    sample_rate: int
    mode: str
    prompt_cache_hit: bool = False
    prompt_cache_used: bool = False
    timings_ms: dict[str, float] | None = None
    index: int = 0
    text: str = ""

    @property
    def duration_seconds(self) -> float:
        return float(len(self.waveform)) / float(self.sample_rate)


class FakeEngine:
    """Fast deterministic tone generator used for tests and local UI work."""

    def __init__(self, delay_ms: int = 0) -> None:
        self.delay_ms = max(0, int(delay_ms))
        self.sample_rate = 24000
        self._prompts: set[str] = set()

    def prewarm_prompt(
        self,
        *,
        prompt_cache_key: str,
        ref_audio_path: str,
        ref_text: Optional[str] = None,
    ) -> bool:
        """Mirror ``ServingEngine.prewarm_prompt`` for fake-engine tests."""
        if prompt_cache_key in self._prompts:
            return False
        self._prompts.add(prompt_cache_key)
        return True

    def describe(self) -> dict[str, Any]:
        return {
            "model": "mojo-fake-1",
            "device": "cpu",
            "dtype": "float32",
            "sample_rate": self.sample_rate,
            "asr_enabled": True,
            "asr_available": True,
            "asr_model": "fake",
            "asr_device": "cpu",
            "asr_error": None,
            "prompt_cache_enabled": True,
            "load_seconds": 0.0,
            "fake": True,
        }

    def synthesize(
        self,
        text: str,
        *,
        language: Optional[str] = None,
        instruct: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        ref_text: Optional[str] = None,
        speed: Optional[float] = None,
        duration: Optional[float] = None,
        options: Optional[dict[str, Any]] = None,
    ) -> FakeSynthesisResult:
        t0 = time.perf_counter()
        text = (text or "").strip()
        if not text:
            raise ValueError("text must not be empty")
        instruct = (instruct or "").strip() or None
        if instruct and (prompt_cache_key or ref_audio_path):
            raise ValueError("instruct cannot be combined with a reference voice")
        if instruct:
            mode = "design"
        elif prompt_cache_key or ref_audio_path:
            mode = "clone"
        else:
            mode = "auto"

        hit = False
        used = bool(prompt_cache_key)
        if prompt_cache_key:
            if prompt_cache_key in self._prompts:
                hit = True
            else:
                self._prompts.add(prompt_cache_key)
        elif ref_audio_path:
            pass

        # Deterministic length and pitch from the text.
        if duration is not None:
            seconds = float(duration)
        else:
            base = min(12.0, max(0.35, len(text) / 18.0))
            seconds = base / float(speed or 1.0)
        seconds = min(max(seconds, 0.2), 30.0)
        effective_duration = seconds

        if self.delay_ms:
            time.sleep(self.delay_ms / 1000.0)

        digest = hashlib.sha256(
            (text + "|" + str(instruct or "") + "|" + str(language or "")).encode("utf-8")
        ).hexdigest()
        base_freq = 170.0 + (int(digest[:2], 16) % 90)
        n = int(self.sample_rate * effective_duration)
        t = np.arange(n, dtype=np.float32) / float(self.sample_rate)
        envelope = np.ones_like(t)
        attack = max(1, int(0.02 * self.sample_rate))
        release = max(1, int(0.04 * self.sample_rate))
        envelope[:attack] = np.linspace(0.0, 1.0, attack, dtype=np.float32)
        envelope[-release:] = np.linspace(1.0, 0.0, release, dtype=np.float32)
        wobble = 1.0 + 0.15 * np.sin(2.0 * math.pi * 3.0 * t)
        wave = (
            0.22 * np.sin(2.0 * math.pi * base_freq * t)
            + 0.10 * np.sin(2.0 * math.pi * base_freq * 1.5 * t + 0.7)
        ) * envelope * wobble
        waveform = wave.astype(np.float32)
        elapsed = (time.perf_counter() - t0) * 1000.0
        return FakeSynthesisResult(
            waveform=waveform,
            sample_rate=self.sample_rate,
            mode=mode,
            prompt_cache_hit=hit,
            prompt_cache_used=used,
            timings_ms={"prompt_ms": round(elapsed * 0.05, 3), "generate_ms": round(elapsed * 0.95, 3)},
        )

    def synthesize_stream(
        self,
        text: str,
        *,
        language: Optional[str] = None,
        instruct: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        ref_text: Optional[str] = None,
        speed: Optional[float] = None,
        duration: Optional[float] = None,
        options: Optional[dict[str, Any]] = None,
        max_chunk_chars: int = 120,
        min_chunk_chars: int = 8,
    ):
        """Yield deterministic per-sentence chunks for streaming tests."""
        from dataclasses import replace

        text = (text or "").strip()
        if not text:
            raise ValueError("text must not be empty")
        pieces = [p.strip() for p in re.split(r"(?<=[.!?。！？\n])\s*", text) if p.strip()]
        chunks: list[str] = []
        for piece in pieces:
            while len(piece) > max(40, max_chunk_chars):
                cut = piece.rfind(", ", 0, max(40, max_chunk_chars))
                if cut < max_chunk_chars // 2:
                    cut = piece.rfind(" ", 0, max(40, max_chunk_chars))
                if cut < max_chunk_chars // 2:
                    break
                chunks.append(piece[: cut + 1].strip())
                piece = piece[cut + 1 :].strip()
            if piece:
                chunks.append(piece)
        total_chars = max(1, sum(len(c) for c in chunks))
        for index, piece in enumerate(chunks):
            chunk_duration = (
                max(0.2, float(duration) * len(piece) / total_chars)
                if duration is not None
                else None
            )
            res = self.synthesize(
                piece,
                language=language,
                instruct=instruct,
                prompt_cache_key=prompt_cache_key,
                ref_audio_path=ref_audio_path,
                ref_text=ref_text,
                speed=speed,
                duration=chunk_duration,
                options=options,
            )
            yield replace(res, index=index, text=piece)


def _ensure_fork_importable() -> None:
    """Allow running from a checkout without ``pip install -e ./engine``."""
    try:
        import omnivoice.serving  # noqa: F401

        return
    except Exception:
        pass
    engine_dir = Path(__file__).resolve().parent.parent / "engine"
    if (engine_dir / "omnivoice").is_dir():
        path = str(engine_dir)
        if path not in sys.path:
            sys.path.insert(0, path)


def _build_real_engine(settings: Any) -> Any:
    _ensure_fork_importable()
    try:
        from omnivoice.serving import ServingConfig, ServingEngine
    except Exception as exc:  # pragma: no cover - depends on install
        raise EngineUnavailableError(
            "Cannot import omnivoice.serving. Run `git submodule update --init --recursive` "
            f"and `pip install -e ./engine --no-deps` (or `pip install -e ./engine`). Error: {exc}"
        ) from exc

    config = ServingConfig(
        model=settings.omnivoice_model,
        device=settings.omnivoice_device,
        dtype=settings.omnivoice_dtype,
        enable_asr=settings.omnivoice_enable_asr,
        asr_model=settings.omnivoice_asr_model,
        asr_device=settings.omnivoice_asr_device,
        prompt_cache_dir=str(settings.prompts_dir),
    )
    return ServingEngine.load(config)


class EngineManager:
    """Owns engine lifecycle and serialises inference on one worker thread."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.engine: Any = None
        self.status: str = "stopped"  # stopped | loading | ready | error
        self.error: Optional[str] = None
        self.info: Optional[dict[str, Any]] = None
        self.ready_at: Optional[datetime] = None
        self._load_task: Optional[asyncio.Task] = None
        self._load_done = asyncio.Event()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._inflight = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self.status == "ready" and self.engine is not None

    @property
    def asr_available(self) -> bool:
        if self.status == "ready":
            return bool((self.info or {}).get("asr_available"))
        if self.status == "error":
            return False
        if self.settings.engine == "fake":
            return True
        return bool(self.settings.omnivoice_enable_asr)

    @property
    def inflight(self) -> int:
        return self._inflight

    def start_loading(self) -> None:
        if self.status in {"loading", "ready"}:
            return
        if self._load_task is not None and not self._load_task.done():
            return
        self.status = "loading"
        self.error = None
        self._load_done.clear()
        self._load_task = asyncio.create_task(self._load(), name="mojo-engine-load")

    async def reload(self) -> None:
        """Try loading again after an error/stop (never while ready/loading)."""
        if self.status in {"loading", "ready"}:
            raise EngineError(f"engine is {self.status}")
        if self._load_task is not None and not self._load_task.done():
            raise EngineError("engine is loading")
        self.engine = None
        self.info = None
        self.ready_at = None
        self.start_loading()
        await self._load_done.wait()

    async def _load(self) -> None:
        started = time.perf_counter()
        try:
            if self.settings.engine == "fake":
                engine = FakeEngine(self.settings.fake_engine_delay_ms)
            else:
                engine = await asyncio.to_thread(_build_real_engine, self.settings)
            self.engine = engine
            self.info = engine.describe()
            self.ready_at = utcnow()
            self.status = "ready"
            self.error = None
            logger.info(
                "Engine ready in %.1fs (%s)",
                time.perf_counter() - started,
                self.info.get("device"),
            )
        except asyncio.CancelledError:
            self.status = "stopped" if not self.ready else self.status
            raise
        except Exception as exc:
            self.engine = None
            self.info = None
            self.status = "error"
            self.error = f"{type(exc).__name__}: {exc}"
            logger.exception("Engine failed to load: %s", exc)
        finally:
            self._load_done.set()

    def shutdown(self) -> None:
        if self._load_task is not None and not self._load_task.done():
            self._load_task.cancel()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    # ------------------------------------------------------------------
    # Inference
    # ------------------------------------------------------------------
    def _get_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mojo-engine")
        return self._executor

    async def _wait_ready(self, timeout: float) -> None:
        if self.ready:
            return
        if self.status == "stopped":
            self.start_loading()
        if self.status == "error":
            raise EngineUnavailableError(self.error or "engine failed to load")
        try:
            await asyncio.wait_for(self._load_done.wait(), timeout=max(0.001, timeout))
        except asyncio.TimeoutError as exc:
            raise EngineTimeoutError("queue timeout while waiting for the engine to load") from exc
        if not self.ready:
            raise EngineUnavailableError(self.error or "engine is not ready")

    async def synthesize(
        self,
        *,
        text: str,
        language: Optional[str] = None,
        instruct: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        ref_text: Optional[str] = None,
        speed: Optional[float] = None,
        duration: Optional[float] = None,
        options: Optional[dict[str, Any]] = None,
    ) -> tuple[Any, float, float]:
        """Run inference on the single worker thread.

        Returns ``(result, queue_ms, processing_ms)``. ``queue_ms`` includes
        waiting for model loading, the worker queue and start latency.
        """
        wait_started = time.monotonic()
        total_timeout = float(self.settings.tts_queue_timeout_seconds)
        await self._wait_ready(total_timeout)
        if not self.ready:
            raise EngineUnavailableError(self.error or "engine is not ready")
        remaining = max(0.001, total_timeout - (time.monotonic() - wait_started))
        engine = self.engine
        loop = asyncio.get_running_loop()

        def _work() -> tuple[Any, float, float]:
            worker_start = time.monotonic()
            result = engine.synthesize(
                text,
                language=language,
                instruct=instruct,
                prompt_cache_key=prompt_cache_key,
                ref_audio_path=ref_audio_path,
                ref_text=ref_text,
                speed=speed,
                duration=duration,
                options=options,
            )
            worker_end = time.monotonic()
            return result, worker_start, worker_end

        self._inflight += 1
        try:
            future = loop.run_in_executor(self._get_executor(), _work)
            try:
                result, worker_start, worker_end = await asyncio.wait_for(future, timeout=remaining)
            except asyncio.TimeoutError as exc:
                raise EngineTimeoutError(
                    "engine queue timeout: the request waited too long for the worker"
                ) from exc
        finally:
            self._inflight = max(0, self._inflight - 1)
        queue_ms = round(max(0.0, (worker_start - wait_started) * 1000.0), 2)
        processing_ms = round(max(0.0, (worker_end - worker_start) * 1000.0), 2)
        return result, queue_ms, processing_ms

    async def synthesize_stream(
        self,
        *,
        text: str,
        language: Optional[str] = None,
        instruct: Optional[str] = None,
        prompt_cache_key: Optional[str] = None,
        ref_audio_path: Optional[str] = None,
        ref_text: Optional[str] = None,
        speed: Optional[float] = None,
        duration: Optional[float] = None,
        options: Optional[dict[str, Any]] = None,
    ):
        """Yield ``(chunk, queue_ms, processing_ms)`` as each sentence is ready.

        The synchronous generator runs on the single inference worker; chunks are
        pushed to an asyncio queue from that thread so the HTTP response can
        start streaming before the last sentence is synthesized.
        """
        wait_started = time.monotonic()
        total_timeout = float(self.settings.tts_queue_timeout_seconds)
        await self._wait_ready(total_timeout)
        if not self.ready:
            raise EngineUnavailableError(self.error or "engine is not ready")
        engine = self.engine
        if not hasattr(engine, "synthesize_stream"):
            result, queue_ms, processing_ms = await self.synthesize(
                text=text,
                language=language,
                instruct=instruct,
                prompt_cache_key=prompt_cache_key,
                ref_audio_path=ref_audio_path,
                ref_text=ref_text,
                speed=speed,
                duration=duration,
                options=options,
            )
            yield result, queue_ms, processing_ms
            return

        loop = asyncio.get_running_loop()
        out: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        stop = threading.Event()

        def _emit(kind: str, payload: Any) -> None:
            loop.call_soon_threadsafe(out.put_nowait, (kind, payload))

        def _work() -> None:
            worker_start = time.monotonic()
            try:
                gen = engine.synthesize_stream(
                    text,
                    language=language,
                    instruct=instruct,
                    prompt_cache_key=prompt_cache_key,
                    ref_audio_path=ref_audio_path,
                    ref_text=ref_text,
                    speed=speed,
                    duration=duration,
                    options=options,
                )
                for chunk in gen:
                    if stop.is_set():
                        break
                    _emit("chunk", (chunk, worker_start))
                if not stop.is_set():
                    _emit("done", None)
            except Exception as exc:
                if not stop.is_set():
                    _emit("error", exc)
            finally:
                _emit("end", None)

        self._inflight += 1
        try:
            loop.run_in_executor(self._get_executor(), _work)
            while True:
                remaining = total_timeout - (time.monotonic() - wait_started)
                if remaining <= 0:
                    raise EngineTimeoutError("engine queue timeout while streaming")
                try:
                    kind, payload = await asyncio.wait_for(out.get(), timeout=remaining)
                except asyncio.TimeoutError as exc:
                    raise EngineTimeoutError("engine queue timeout while streaming") from exc
                if kind == "chunk":
                    chunk, worker_start = payload
                    queue_ms = round(max(0.0, (worker_start - wait_started) * 1000.0), 2)
                    processing_ms = round(max(0.0, (time.monotonic() - worker_start) * 1000.0), 2)
                    yield chunk, queue_ms, processing_ms
                elif kind == "error":
                    raise payload
                elif kind == "done" or kind == "end":
                    break
        finally:
            stop.set()
            self._inflight = max(0, self._inflight - 1)

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        info = self.info or {}
        return {
            "engine": self.settings.engine,
            "status": self.status,
            "ready": self.ready,
            "loading": self.status == "loading",
            "error": self.error,
            "ready_at": iso_utc(self.ready_at),
            "inflight": self._inflight,
            "queue_timeout_seconds": self.settings.tts_queue_timeout_seconds,
            "model": info.get("model") or self.settings.omnivoice_model,
            "device": info.get("device"),
            "dtype": info.get("dtype"),
            "sample_rate": info.get("sample_rate"),
            "asr_enabled": bool(self.settings.omnivoice_enable_asr) if self.settings.engine != "fake" else True,
            "asr_available": bool(info.get("asr_available")) if info else self.asr_available,
            "asr_model": info.get("asr_model"),
            "asr_error": info.get("asr_error"),
            "prompt_cache_enabled": bool(info.get("prompt_cache_enabled")),
            "load_seconds": info.get("load_seconds"),
            "details": info,
        }
