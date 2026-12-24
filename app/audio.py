"""Audio encoding helpers.

WAV/FLAC/MP3/Opus/FLAC are written with libsndfile (soundfile), so they need
no ffmpeg. AAC (and an optional fallback for the other compressed formats) uses
ffmpeg, falling back to the static binary shipped by ``imageio-ffmpeg`` when
the system ffmpeg is missing or broken.
"""

from __future__ import annotations

import functools
import io
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

CONTENT_TYPES = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "flac": "audio/flac",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "pcm": "audio/pcm",
}
EXTENSIONS = {
    "mp3": "mp3",
    "wav": "wav",
    "flac": "flac",
    "opus": "opus",
    "aac": "aac",
    "pcm": "pcm",
}


class AudioEncodingError(RuntimeError):
    """Raised when the requested output format cannot be encoded."""


@dataclass
class EncodedAudio:
    data: bytes
    content_type: str
    extension: str
    format: str


def _probe_ffmpeg(path: str) -> bool:
    if not path:
        return False
    try:
        proc = subprocess.run(
            [path, "-hide_banner", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


@functools.lru_cache(maxsize=8)
def resolve_ffmpeg(configured: str = "ffmpeg") -> str | None:
    """Return a working ffmpeg executable path, or ``None``."""
    candidates: list[str] = []
    if configured:
        if os.path.isabs(configured) or os.sep in configured:
            candidates.append(configured)
        else:
            found = shutil.which(configured)
            if found:
                candidates.append(found)
    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK) and _probe_ffmpeg(candidate):
            return candidate
    # Static fallback (optional dependency).
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and _probe_ffmpeg(exe):
            return exe
    except Exception:
        pass
    return None


def ffmpeg_available(configured: str = "ffmpeg") -> bool:
    return resolve_ffmpeg(configured) is not None


def _normalize_waveform(waveform: np.ndarray) -> np.ndarray:
    arr = np.asarray(waveform, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        raise AudioEncodingError("cannot encode empty audio")
    arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
    return np.clip(arr, -1.0, 1.0)


def _encode_ffmpeg(waveform: np.ndarray, sample_rate: int, fmt: str, ffmpeg_bin: str) -> bytes:
    exe = resolve_ffmpeg(ffmpeg_bin)
    if not exe:
        raise AudioEncodingError("ffmpeg is not available for this format")
    codec_args: dict[str, list[str]] = {
        "aac": ["-c:a", "aac", "-b:a", "128k", "-f", "adts"],
        "mp3": ["-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3"],
        "opus": ["-c:a", "libopus", "-b:a", "96k", "-f", "ogg"],
    }
    if fmt not in codec_args:
        raise AudioEncodingError(f"no ffmpeg encoder configured for {fmt}")
    cmd = [
        exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "f32le",
        "-ar",
        str(sample_rate),
        "-ac",
        "1",
        "-i",
        "pipe:0",
        *codec_args[fmt],
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=waveform.astype("<f4").tobytes(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
            check=False,
        )
    except Exception as exc:
        raise AudioEncodingError(f"ffmpeg failed to run: {exc}") from exc
    if proc.returncode != 0 or not proc.stdout:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip()[:300]
        raise AudioEncodingError(f"ffmpeg could not encode {fmt}: {detail or 'unknown error'}")
    return proc.stdout


def encode_audio(
    waveform: np.ndarray,
    sample_rate: int,
    fmt: str,
    ffmpeg_bin: str = "ffmpeg",
) -> EncodedAudio:
    """Encode mono float waveform as the requested format."""
    arr = _normalize_waveform(waveform)
    if fmt not in CONTENT_TYPES:
        raise AudioEncodingError(f"unsupported format: {fmt}")

    if fmt == "pcm":
        data = (arr * 32767.0).astype("<i2").tobytes()
        return EncodedAudio(data, CONTENT_TYPES[fmt], EXTENSIONS[fmt], fmt)

    sf_formats: dict[str, tuple[str, str]] = {
        "wav": ("WAV", "PCM_16"),
        "flac": ("FLAC", "PCM_16"),
        "mp3": ("MP3", "MPEG_LAYER_III"),
        "opus": ("OGG", "OPUS"),
    }
    if fmt in sf_formats:
        container, subtype = sf_formats[fmt]
        buf = io.BytesIO()
        try:
            sf.write(buf, arr, sample_rate, format=container, subtype=subtype)
            data = buf.getvalue()
            if data:
                return EncodedAudio(data, CONTENT_TYPES[fmt], EXTENSIONS[fmt], fmt)
        except Exception:
            # Older libsndfile builds may lack MP3/Opus writing; try ffmpeg.
            pass
        data = _encode_ffmpeg(arr, sample_rate, fmt, ffmpeg_bin)
        return EncodedAudio(data, CONTENT_TYPES[fmt], EXTENSIONS[fmt], fmt)

    # aac
    data = _encode_ffmpeg(arr, sample_rate, fmt, ffmpeg_bin)
    return EncodedAudio(data, CONTENT_TYPES[fmt], EXTENSIONS[fmt], fmt)


def audio_duration_seconds(waveform: np.ndarray, sample_rate: int) -> float:
    arr = np.asarray(waveform)
    if sample_rate <= 0:
        return 0.0
    return round(float(arr.size) / float(sample_rate), 3)


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def probe_audio_bytes_duration(data: bytes, filename: str = "") -> float | None:
    """Best-effort duration of in-memory audio bytes (for ASR metering)."""
    if not data:
        return 0.0
    try:
        info = sf.info(io.BytesIO(data))
        if info.samplerate:
            return round(float(info.frames) / float(info.samplerate), 3)
    except Exception:
        pass
    import tempfile

    suffix = Path(filename or "").suffix[:16] or ".audio"
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
            tmp.write(data)
            tmp.flush()
            return probe_audio_duration(Path(tmp.name))
    except Exception:
        return None


def probe_audio_duration(path: Path) -> float | None:
    """Best-effort duration of a stored audio file (seconds)."""
    try:
        info = sf.info(str(path))
        if info.samplerate:
            return round(float(info.frames) / float(info.samplerate), 3)
    except Exception:
        pass
    try:
        exe = resolve_ffmpeg("ffmpeg")
        if not exe:
            return None
        proc = subprocess.run(
            [
                exe,
                "-hide_banner",
                "-i",
                str(path),
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        text = (proc.stderr or b"").decode("utf-8", "replace")
        for line in text.splitlines():
            if "Duration:" in line:
                raw = line.split("Duration:", 1)[1].strip().split(",")[0].strip()
                hours, minutes, seconds = raw.split(":")
                return round(int(hours) * 3600 + int(minutes) * 60 + float(seconds), 3)
    except Exception:
        return None
    return None
