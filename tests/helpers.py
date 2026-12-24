"""Test helpers shared across test modules."""

from __future__ import annotations

from typing import Any

import httpx

ADMIN_CREDS = {"username": "admin", "password": "adminpass123"}


async def login_admin(client: httpx.AsyncClient) -> str:
    r = await client.post("/api/admin/login", json=ADMIN_CREDS)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True
    assert data["user"]["username"] == "admin"
    return data["csrf_token"]


async def admin_headers(client: httpx.AsyncClient) -> dict[str, str]:
    csrf = await login_admin(client)
    return {"X-CSRF-Token": csrf}


async def create_key(
    client: httpx.AsyncClient,
    csrf: str,
    **payload: Any,
) -> dict[str, Any]:
    body = {"name": "test key"}
    body.update(payload)
    r = await client.post("/api/admin/keys", json=body, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 201, r.text
    return r.json()


async def make_key(client: httpx.AsyncClient, **payload: Any) -> str:
    csrf = await login_admin(client)
    data = await create_key(client, csrf, **payload)
    return data["api_key"]


def bearer(raw_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw_key}"}


def assert_error(
    response: httpx.Response,
    status: int,
    code: str,
    *,
    param: str | None = None,
) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert "error" in body, body
    err = body["error"]
    assert err["code"] == code, err
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["type"], str) and err["type"]
    assert isinstance(err["request_id"], str) and err["request_id"]
    assert response.headers.get("x-request-id") == err["request_id"]
    if param is not None:
        assert err["param"] == param, err
    return err
