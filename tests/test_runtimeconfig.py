"""Admin runtime configuration (ASR/LLM models, TTS default steps, deploy dispatch)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.runtimeconfig import apply_config, load_config, validate_config
from app.tts import build_native_job
from tests.conftest import run_app
from tests.helpers import assert_error, login_admin

DEPLOY_URL = "https://api.github.com/repos/INNORIA/mojo-live-tts/actions/workflows/deploy.yml/dispatches"


@pytest.mark.asyncio
async def test_runtime_config_defaults_and_persistence(client: httpx.AsyncClient, services: Any) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}

    r = await client.get("/api/admin/runtime-config", headers=h)
    assert r.status_code == 200
    data = r.json()
    assert data["object"] == "runtime_config"
    assert data["config"]["llm_model"] == "Qwen/Qwen3-14B-AWQ"
    assert data["config"]["asr_model"] == "CohereLabs/cohere-transcribe-2.0-vllm"
    assert data["config"]["default_num_step"] is None
    assert data["config"]["default_speed"] is None
    assert len(data["presets"]["llm"]) >= 2
    assert len(data["presets"]["asr"]) >= 2
    assert data["deploy"]["configured"] is False

    r = await client.put(
        "/api/admin/runtime-config",
        json={
            "default_num_step": 16,
            "default_speed": 1.1,
            "asr_model": "CohereLabs/cohere-transcribe-2.0-nano-vllm",
        },
        headers=h,
    )
    assert r.status_code == 200
    cfg = r.json()["config"]
    assert cfg["default_num_step"] == 16
    assert cfg["default_speed"] == 1.1
    assert cfg["asr_model"] == "CohereLabs/cohere-transcribe-2.0-nano-vllm"
    assert services.settings.default_num_step == 16
    assert services.settings.default_speed == 1.1
    assert services.settings.asr_model == "cohere"

    # Persisted in runtime_config; a fresh load sees the same values.
    assert (await load_config(services.db))["default_num_step"] == 16
    assert (await load_config(services.db))["default_speed"] == 1.1
    sys_info = (await client.get("/api/admin/system", headers=h)).json()
    assert sys_info["runtime_config"]["default_num_step"] == 16
    assert sys_info["settings"]["default_num_step"] == 16
    assert sys_info["settings"]["default_speed"] == 1.1

    # Default step is applied to new jobs, explicit per-request options win.
    payload = {"model": "mojo-tts-1", "text": "Xin chào"}
    from app.schemas import TTSRequestIn

    job = build_native_job(TTSRequestIn(**payload), settings=services.settings, source="test")
    assert job.options["num_step"] == 16
    assert "normalize_text" not in job.options
    assert job.speed == 1.1
    job_raw = build_native_job(
        TTSRequestIn(**{**payload, "options": {"normalize_text": False}}),
        settings=services.settings,
        source="test",
    )
    assert job_raw.options["normalize_text"] is False
    job2 = build_native_job(
        TTSRequestIn(**{**payload, "options": {"num_step": 24}, "speed": 1.0}),
        settings=services.settings,
        source="test",
    )
    assert job2.options["num_step"] == 24
    assert job2.speed == 1.0

    r = await client.put(
        "/api/admin/runtime-config", json={"default_num_step": None, "default_speed": None}, headers=h
    )
    assert r.status_code == 200
    assert r.json()["config"]["default_num_step"] is None
    assert r.json()["config"]["default_speed"] is None


@pytest.mark.asyncio
async def test_runtime_config_external_llm_applies_immediately(client: httpx.AsyncClient, services: Any) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}
    r = await client.put(
        "/api/admin/runtime-config",
        json={"llm_mode": "external", "llm_external_base_url": "https://llm.example.test/v1"},
        headers=h,
    )
    assert r.status_code == 200
    assert services.settings.llm_base_url == "https://llm.example.test/v1"

    r = await client.put(
        "/api/admin/runtime-config",
        json={"llm_mode": "local"},
        headers=h,
    )
    assert r.status_code == 200
    assert services.settings.llm_base_url == "http://mojo-llm:8000/v1"

    r = await client.put(
        "/api/admin/runtime-config",
        json={"llm_mode": "external", "llm_external_base_url": "not-a-url"},
        headers=h,
    )
    assert_error(r, 422, "invalid_config")


@pytest.mark.asyncio
async def test_runtime_config_deploy_dispatch(tmp_path: Any) -> None:
    dispatched: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response | None:
        if str(request.url) == DEPLOY_URL and request.method == "POST":
            import json

            dispatched.append(json.loads(request.content))
            return httpx.Response(204)
        return None

    async with run_app(
        tmp_path,
        extra_handler=handler,
        deploy_github_token="ghp_test_token",
        deploy_github_repo="INNORIA/mojo-live-tts",
    ) as (application, _mock):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://testserver"
        ) as client:
            csrf = await login_admin(client)
            h = {"X-CSRF-Token": csrf}
            r = await client.get("/api/admin/runtime-config", headers=h)
            assert r.json()["deploy"]["configured"] is True

            r = await client.put(
                "/api/admin/runtime-config",
                json={"llm_model": "Qwen/Qwen3-8B-AWQ", "deploy": True},
                headers=h,
            )
            assert r.status_code == 200
            out = r.json()
            assert out["deploy"]["dispatched"] is True
            assert out["deploy"]["status"] == "queued"
            assert len(dispatched) == 1
            assert dispatched[0]["ref"] == "main"
            assert dispatched[0]["inputs"]["llm_model"] == "Qwen/Qwen3-8B-AWQ"
            assert dispatched[0]["inputs"]["deploy_units"] == "true"

            audits = (
                await client.get("/api/admin/audit", headers=h, params={"limit": 10})
            ).json()["data"]
            assert any(a["action"] == "runtime_config.update" for a in audits)


def test_validate_config_rejects_bad_values() -> None:
    with pytest.raises(Exception) as exc:
        validate_config({"llm_gpu_utilization": 2.0})
    assert exc.value.code == "invalid_config"
    with pytest.raises(Exception) as exc:
        validate_config({"default_num_step": 0})
    assert exc.value.code == "invalid_config"
    assert validate_config({"default_num_step": "16"})["default_num_step"] == 16
    with pytest.raises(Exception) as exc:
        validate_config({"default_speed": 2.0})
    assert exc.value.code == "invalid_config"
    assert validate_config({"default_speed": "1.1"})["default_speed"] == 1.1


def test_apply_config_restores_local_base_url(services: Any) -> None:
    services.settings._local_llm_base_url = "http://mojo-llm:8000/v1"
    services.settings.llm_base_url = "https://other.test/v1"
    apply_config(services, validate_config({"llm_mode": "local"}))
    assert services.settings.llm_base_url == "http://mojo-llm:8000/v1"
