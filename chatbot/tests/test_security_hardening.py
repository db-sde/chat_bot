"""Admin endpoints fail closed, and responses carry hardening headers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from main import app

ADMIN_ROUTES = ["/admin/reindex", "/admin/metrics/reset"]


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def _set_admin_key(client: TestClient, key: str | None) -> str | None:
    settings = client.app.state.service.settings
    previous = settings.admin_api_key
    object.__setattr__(settings, "admin_api_key", key)
    return previous


@pytest.mark.parametrize("route", ADMIN_ROUTES)
def test_admin_routes_are_closed_when_no_key_is_configured(client, route: str) -> None:
    previous = _set_admin_key(client, None)
    try:
        anonymous = client.post(route)
        guessing = client.post(route, headers={"Authorization": "Bearer "})
    finally:
        _set_admin_key(client, previous)

    assert anonymous.status_code == 503
    assert guessing.status_code == 503


@pytest.mark.parametrize("route", ADMIN_ROUTES)
@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer wrong", "bearer s3cret-admin-key", "s3cret-admin-key"],
)
def test_admin_routes_reject_missing_or_wrong_credentials(
    client, route: str, header: str | None
) -> None:
    previous = _set_admin_key(client, "s3cret-admin-key")
    try:
        headers = {"Authorization": header} if header is not None else {}
        response = client.post(route, headers=headers)
    finally:
        _set_admin_key(client, previous)

    assert response.status_code == 401


def test_admin_route_accepts_the_configured_key(client) -> None:
    previous = _set_admin_key(client, "s3cret-admin-key")
    try:
        response = client.post(
            "/admin/metrics/reset", headers={"Authorization": "Bearer s3cret-admin-key"}
        )
    finally:
        _set_admin_key(client, previous)

    assert response.status_code == 200


def test_every_response_carries_hardening_headers(client) -> None:
    for path in ("/health", "/widget.js", "/api/widget/config/degreebaba", "/no-such-route"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["referrer-policy"] == "no-referrer", path
        assert headers["x-frame-options"] == "DENY", path


def test_guide_context_rejects_oversized_identifiers(client) -> None:
    url = "/api/widget/guide/context"
    too_long = "x" * 201
    assert client.get(url, params={"session_id": too_long}).status_code == 422
    assert client.get(url, params={"entity_id": too_long}).status_code == 422
    assert client.get(url, params={"session_id": ""}).status_code == 422
    assert client.get(url, params={"session_id": "ok-session"}).status_code == 200
