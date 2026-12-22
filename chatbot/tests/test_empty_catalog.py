"""The bundled catalog ships empty: the service must boot, serve and accept data."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from data.loader import SAMPLE_CATALOG_PATH, CatalogStore
from main import app


def test_bundled_catalog_keeps_its_shape_and_holds_no_records() -> None:
    assert json.loads(Path(SAMPLE_CATALOG_PATH).read_text(encoding="utf-8")) == {"entities": []}


def test_empty_bundled_catalog_loads() -> None:
    store = asyncio.run(CatalogStore().load())

    assert len(store) == 0


def test_widget_endpoints_still_answer_with_no_records() -> None:
    with TestClient(app) as client:
        health = client.get("/health")
        home = client.get("/api/widget/guide/context", params={"page_type": "homepage"})
        unknown = client.get(
            "/api/widget/guide/context",
            params={"page_type": "university", "university": "anything"},
        )
        universities = client.get("/api/widget/guide/catalog/universities")
        programs = client.get("/api/widget/guide/catalog/programs")

    assert health.status_code == 200  # the deploy healthcheck must still pass
    assert health.json()["catalog_entity_count"] == 0
    assert home.status_code == 200
    assert unknown.status_code == 404
    assert universities.status_code == 200 and universities.json()["items"] == []
    assert programs.status_code == 200 and programs.json()["items"] == []
