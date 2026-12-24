"""Long-lived application services attached to ``app.state.services``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from app.config import Settings
from app.db import Database
from app.engine import EngineManager
from app.metrics import Metrics
from app.security import LoginLimiter, SessionSigner, SlidingWindowLimiter
from app.voices import VoiceCatalog


@dataclass
class Services:
    settings: Settings
    db: Database
    engine: EngineManager
    catalog: VoiceCatalog
    http: httpx.AsyncClient
    limiter: SlidingWindowLimiter
    login_limiter: LoginLimiter
    tts: Any
    units: Any
    signer: SessionSigner
    metrics: Metrics
    started_at: datetime
    runtime_config: dict[str, Any] | None = None
