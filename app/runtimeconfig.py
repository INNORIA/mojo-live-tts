"""Admin-managed runtime configuration for the ASR / LLM service units.

Persisted in ``runtime_config`` (SQLite) so changes survive container restarts.
Local model changes are applied on the host by the GitHub Actions
``workflow_dispatch`` (the app container has no Docker socket); switching the
LLM to an external OpenAI-compatible endpoint takes effect immediately in-process.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.db import RuntimeConfig
from app.errors import APIError
from app.timeutil import iso_utc, utcnow

logger = logging.getLogger("mojo.runtimeconfig")

CONFIG_KEY = "service_units"

LLM_PRESETS: list[dict[str, Any]] = [
    {"id": "qwen3-14b-awq", "label": "Qwen3 14B AWQ (mặc định · ~17 GB VRAM)", "model": "Qwen/Qwen3-14B-AWQ"},
    {"id": "qwen3-8b-awq", "label": "Qwen3 8B AWQ (nhẹ hơn · ~11 GB VRAM)", "model": "Qwen/Qwen3-8B-AWQ"},
    {"id": "qwen3.5-4b-awq", "label": "Qwen3.5 4B AWQ 4-bit (nhẹ nhất)", "model": "cyankiwi/Qwen3.5-4B-AWQ-4bit"},
    {"id": "qwen3.5-9b-awq", "label": "Qwen3.5 9B AWQ 4-bit", "model": "axteam/Qwen3.5-9B-AWQ-4bit"},
    {"id": "qwen3.5-9b-w4a16", "label": "Qwen3.5 9B W4A16", "model": "RedHatAI/Qwen3.5-9B-quantized.w4a16"},
]

ASR_PRESETS: list[dict[str, Any]] = [
    {"id": "cohere-2", "label": "Cohere Transcribe 2.0 2B (chính xác nhất)", "model": "CohereLabs/cohere-transcribe-2.0-vllm"},
    {"id": "cohere-2-nano", "label": "Cohere Transcribe 2.0 Nano 450M (tiết kiệm VRAM)", "model": "CohereLabs/cohere-transcribe-2.0-nano-vllm"},
]

DEFAULT_CONFIG: dict[str, Any] = {
    "llm_mode": "local",
    "llm_model": "Qwen/Qwen3-14B-AWQ",
    "llm_external_base_url": "",
    "asr_model": "CohereLabs/cohere-transcribe-2.0-vllm",
    "llm_gpu_utilization": 0.55,
    "asr_gpu_utilization": 0.32,
    "default_num_step": None,
    "default_speed": None,
}

_HF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,149}$")


def validate_config(values: dict[str, Any], *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and normalize an admin config patch."""
    merged = {**(base or DEFAULT_CONFIG), **values}
    mode = str(merged.get("llm_mode") or "local").strip().lower()
    if mode not in {"local", "external"}:
        raise APIError(422, "invalid_config", "llm_mode must be 'local' or 'external'.", param="llm_mode")
    llm_model = str(merged.get("llm_model") or "").strip()
    asr_model = str(merged.get("asr_model") or "").strip()
    for name, value in (("llm_model", llm_model), ("asr_model", asr_model)):
        if not _HF_ID.match(value):
            raise APIError(422, "invalid_config", f"{name} must be a valid Hugging Face model id.", param=name)
    external = str(merged.get("llm_external_base_url") or "").strip().rstrip("/")
    if mode == "external":
        parsed = urlparse(external)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise APIError(
                422,
                "invalid_config",
                "llm_external_base_url must be an http(s) URL when llm_mode='external'.",
                param="llm_external_base_url",
            )
        external = external.rstrip("/")
    utils: dict[str, float] = {}
    for name in ("llm_gpu_utilization", "asr_gpu_utilization"):
        try:
            num = float(merged.get(name, DEFAULT_CONFIG[name]))
        except (TypeError, ValueError) as exc:
            raise APIError(422, "invalid_config", f"{name} must be a number.", param=name) from exc
        if not 0.05 <= num <= 0.95:
            raise APIError(422, "invalid_config", f"{name} must be between 0.05 and 0.95.", param=name)
        utils[name] = round(num, 3)
    raw_steps = merged.get("default_num_step")
    if raw_steps in (None, ""):
        num_step = None
    else:
        try:
            num_step = int(raw_steps)
        except (TypeError, ValueError) as exc:
            raise APIError(422, "invalid_config", "default_num_step must be an integer.", param="default_num_step") from exc
        if not 1 <= num_step <= 200:
            raise APIError(422, "invalid_config", "default_num_step must be between 1 and 200.", param="default_num_step")
    raw_speed = merged.get("default_speed")
    if raw_speed in (None, ""):
        speed = None
    else:
        try:
            speed = float(raw_speed)
        except (TypeError, ValueError) as exc:
            raise APIError(422, "invalid_config", "default_speed must be a number.", param="default_speed") from exc
        if not 0.5 <= speed <= 1.5:
            raise APIError(422, "invalid_config", "default_speed must be between 0.5 and 1.5.", param="default_speed")
        speed = round(speed, 4)
    return {
        "llm_mode": mode,
        "llm_model": llm_model,
        "llm_external_base_url": external,
        "asr_model": asr_model,
        "default_num_step": num_step,
        "default_speed": speed,
        **utils,
    }


async def load_config(db: Any) -> dict[str, Any]:
    async with db.sessionmaker() as session:
        row = await session.get(RuntimeConfig, CONFIG_KEY)
    if row is None or not isinstance(row.value_json, dict):
        return dict(DEFAULT_CONFIG)
    try:
        return validate_config(row.value_json)
    except APIError:
        logger.warning("Ignoring invalid stored runtime config")
        return dict(DEFAULT_CONFIG)


async def save_config(db: Any, config: dict[str, Any], actor: str) -> dict[str, Any]:
    now = utcnow()
    async with db.sessionmaker() as session:
        row = await session.get(RuntimeConfig, CONFIG_KEY)
        if row is None:
            row = RuntimeConfig(key=CONFIG_KEY, value_json=dict(config), updated_at=now, updated_by=actor)
            session.add(row)
        else:
            row.value_json = dict(config)
            row.updated_at = now
            row.updated_by = actor
        await session.commit()
    return config


def apply_config(services: Any, config: dict[str, Any]) -> None:
    """Apply persisted settings to the live service object."""
    settings = services.settings
    if not hasattr(settings, "_local_llm_base_url"):
        settings._local_llm_base_url = settings.llm_base_url or "http://mojo-llm:8000/v1"
    settings.llm_model = config["llm_model"]
    # ``config["asr_model"]`` is the HF repo id deployed by workflow_dispatch;
    # vLLM serves it under the fixed alias ``cohere`` (--served-model-name).
    settings.asr_model = "cohere"
    settings.default_num_step = config.get("default_num_step")
    settings.default_speed = config.get("default_speed")
    if config["llm_mode"] == "external":
        settings.llm_base_url = config["llm_external_base_url"]
    else:
        settings.llm_base_url = settings._local_llm_base_url
    services.runtime_config = dict(config)


async def trigger_deploy(services: Any, config: dict[str, Any], actor: str) -> dict[str, Any]:
    """Dispatch the GitHub Actions workflow to recreate mojo-llm / mojo-asr."""
    settings = services.settings
    token = settings.deploy_github_token
    if not token:
        raise APIError(
            409,
            "deploy_not_configured",
            "Local model deployment requires MOJO_DEPLOY_GITHUB_TOKEN on the server.",
            type="invalid_request_error",
        )
    repo = settings.deploy_github_repo
    workflow = settings.deploy_github_workflow
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    inputs = {
        "deploy_units": "true",
        "llm_model": config["llm_model"],
        "asr_model": config["asr_model"],
        "llm_gpu_utilization": str(config["llm_gpu_utilization"]),
        "asr_gpu_utilization": str(config["asr_gpu_utilization"]),
        "requested_by": actor,
    }
    try:
        response = await services.http.post(
            url,
            json={"ref": "main", "inputs": inputs},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=httpx.Timeout(20.0, connect=10.0),
        )
    except httpx.HTTPError as exc:
        raise APIError(502, "deploy_failed", f"Could not reach GitHub Actions: {str(exc)[:200]}", type="api_error") from exc
    if response.status_code >= 400:
        raise APIError(
            502,
            "deploy_failed",
            f"GitHub Actions rejected the dispatch (HTTP {response.status_code}): {response.text[:300]}",
            type="api_error",
        )
    return {
        "dispatched": True,
        "status": "queued",
        "repo": repo,
        "workflow": workflow,
        "inputs": inputs,
        "checked_at": iso_utc(utcnow()),
    }
