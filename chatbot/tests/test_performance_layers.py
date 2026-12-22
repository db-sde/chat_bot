"""The latency optimisations must not change what any request returns."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ResponseError

from config import Settings
from data.loader import CatalogStore
from main import app
from presentation.guided_navigation import guide_context
from response.cards import iter_catalog_entities, related_specialization_names
from session import store as store_module
from session.state import ConversationState
from session.store import SessionStore

FIXTURE_CATALOG = Path(__file__).parent / "fixtures" / "catalog.json"


class NoMemoStore(CatalogStore):
    """The same catalog with every snapshot cache switched off (reference behaviour)."""

    _supports_snapshot_memo = False


@pytest.fixture(scope="module")
def fixture_records() -> list[dict[str, Any]]:
    loaded = asyncio.run(CatalogStore(catalog_path=FIXTURE_CATALOG).load())
    return loaded.export_records()


def _course(entity_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "_meta": {"page_type": "course", "document_title": "Online MBA"},
        "id": entity_id,
        "slug": entity_id,
        "program_name": "Online MBA",
        "university_name": "Demo University",
        **extra,
    }


# ── memoised derivations are exactly the un-memoised ones ───────────────────


def test_guide_context_is_identical_with_and_without_snapshot_memo(
    fixture_records: list[dict[str, Any]],
) -> None:
    memoised = CatalogStore(records=fixture_records)
    reference = NoMemoStore(records=fixture_records)
    assert len(memoised) == len(reference) > 10

    for entity_id in memoised.entities:
        # Twice: the second call is served from the cache and must still match.
        for _ in range(2):
            assert guide_context(memoised, page_type="homepage", entity_id=entity_id) == (
                guide_context(reference, page_type="homepage", entity_id=entity_id)
            ), entity_id


def test_related_specialization_names_match_with_and_without_memo(
    fixture_records: list[dict[str, Any]],
) -> None:
    memoised = CatalogStore(records=fixture_records)
    reference = NoMemoStore(records=fixture_records)
    for entity_id, entity in memoised.entities.items():
        expected = related_specialization_names(reference.get_entity(entity_id), reference)
        assert related_specialization_names(entity, memoised) == expected
        limited = related_specialization_names(entity, memoised, limit=3)
        assert limited == related_specialization_names(
            reference.get_entity(entity_id), reference, limit=3
        )


def test_cached_results_are_independent_copies() -> None:
    catalog = CatalogStore(records=[_course("c1", admission_steps=["Apply", "Pay"])])

    first = guide_context(catalog, page_type="course", entity_id="c1")
    assert first is not None
    first["info"]["admissions"]["steps"].append("MUTATED")
    first["entity"]["name"] = "MUTATED"
    iter_catalog_entities(catalog).clear()

    second = guide_context(catalog, page_type="course", entity_id="c1")
    assert second is not None
    assert second["info"]["admissions"]["steps"] == ["Apply", "Pay"]
    assert second["entity"]["name"] != "MUTATED"
    assert len(iter_catalog_entities(catalog)) == 1


# ── a sync publishes a new snapshot, so nothing stale survives it ───────────


def test_derived_values_follow_a_catalog_replace() -> None:
    catalog = CatalogStore(records=[_course("c1", admission_steps=["Old step"])])
    before = guide_context(catalog, page_type="course", entity_id="c1")
    assert before is not None and before["info"]["admissions"]["steps"] == ["Old step"]

    catalog.replace([_course("c1", admission_steps=["New step"]), _course("c2")])

    after = guide_context(catalog, page_type="course", entity_id="c1")
    assert after is not None and after["info"]["admissions"]["steps"] == ["New step"]
    assert {entity.id for entity in iter_catalog_entities(catalog)} == {"c1", "c2"}


def test_entity_memo_only_caches_entities_the_snapshot_owns() -> None:
    catalog = CatalogStore(records=[_course("c1")])
    owned = catalog.get_entity("c1")
    foreign = owned.model_copy(deep=True)  # same id, different object
    calls: list[str] = []

    def factory() -> str:
        calls.append("run")
        return "value"

    assert catalog.entity_memo(owned, "probe", factory) == "value"
    assert catalog.entity_memo(owned, "probe", factory) == "value"
    assert calls == ["run"]  # owned entity: computed once

    catalog.entity_memo(foreign, "probe", factory)
    catalog.entity_memo(foreign, "probe", factory)
    assert calls == ["run", "run", "run"]  # a lookalike is never served a cached value


def test_by_slug_is_cached_per_snapshot_and_refreshed_on_replace() -> None:
    catalog = CatalogStore(records=[_course("c1")])
    assert catalog.by_slug is catalog.by_slug
    assert set(catalog.by_slug) == {"c1"}

    catalog.replace([_course("c2")])
    assert set(catalog.by_slug) == {"c2"}


# ── session store ───────────────────────────────────────────────────────────


def _state(session_id: str) -> ConversationState:
    return ConversationState(session_id=session_id)


async def test_memory_mirror_is_capped_and_evicts_least_recently_used() -> None:
    store = SessionStore(settings=Settings(redis_url=None), memory_max_sessions=3)

    for name in ("a", "b", "c"):
        await store.set(_state(name))
    assert await store.get("a") is not None  # touch "a": "b" is now the oldest
    await store.set(_state("d"))
    await store.set(_state("e"))

    assert len(store._memory) == 3
    assert await store.get("b") is None
    assert await store.get("c") is None
    for survivor in ("a", "d", "e"):
        assert await store.get(survivor) is not None


async def test_expired_sessions_are_pruned_without_ever_being_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(store_module.time, "monotonic", lambda: now[0])
    store = SessionStore(settings=Settings(redis_url=None), ttl_seconds=60)

    await store.set(_state("abandoned"))
    now[0] += 61
    await store.set(_state("fresh"))

    assert set(store._memory) == {"fresh"}


class GetexRedis:
    def __init__(self, raw: str | None) -> None:
        self.raw = raw
        self.calls: list[str] = []

    async def getex(self, key: str, *, ex: int) -> str | None:
        self.calls.append(f"getex:{ex}")
        return self.raw

    async def get(self, key: str) -> str | None:  # pragma: no cover - must not be used
        self.calls.append("get")
        return self.raw

    async def expire(self, key: str, ttl: int) -> bool:  # pragma: no cover - must not be used
        self.calls.append("expire")
        return True

    async def set(self, key: str, raw: str, *, ex: int) -> bool:
        self.calls.append("set")
        return True


async def test_session_read_is_one_redis_round_trip() -> None:
    redis = GetexRedis(_state("s1").model_dump_json())
    store = SessionStore(redis_client=redis, settings=Settings(redis_url=None), ttl_seconds=90)

    assert await store.get("s1") is not None
    assert redis.calls == ["getex:90"]


async def test_session_write_serialises_once_for_redis_and_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = GetexRedis(None)
    store = SessionStore(redis_client=redis, settings=Settings(redis_url=None))
    dumps: list[int] = []
    original = SessionStore._serialize
    monkeypatch.setattr(
        SessionStore,
        "_serialize",
        staticmethod(lambda state: (dumps.append(1), original(state))[1]),
    )

    await store.set(_state("s1"))

    assert dumps == [1]
    assert redis.calls == ["set"]


class LegacyRedis:
    """Pre-6.2 server: GETEX is rejected, so GET + EXPIRE must take over once."""

    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.calls: list[str] = []

    async def getex(self, key: str, *, ex: int) -> str:
        self.calls.append("getex")
        raise ResponseError("unknown command 'GETEX'")

    async def get(self, key: str) -> str:
        self.calls.append("get")
        return self.raw

    async def expire(self, key: str, ttl: int) -> bool:
        self.calls.append("expire")
        return True


async def test_servers_without_getex_fall_back_to_get_and_expire_and_remember() -> None:
    redis = LegacyRedis(_state("s1").model_dump_json())
    store = SessionStore(redis_client=redis, settings=Settings(redis_url=None))

    assert await store.get("s1") is not None
    assert await store.get("s1") is not None

    assert redis.calls == ["getex", "get", "expire", "get", "expire"]
    assert not store.using_memory


# ── HTTP layer ──────────────────────────────────────────────────────────────


def test_widget_assets_are_compressed_cacheable_and_revalidate_with_304() -> None:
    with TestClient(app) as client:
        first = client.get("/widget.js", headers={"Accept-Encoding": "gzip"})
        etag = first.headers["etag"]
        conditional = client.get("/widget.js", headers={"If-None-Match": etag})
        weak = client.get("/widget.js", headers={"If-None-Match": f"W/{etag}"})
        stale = client.get("/widget.js", headers={"If-None-Match": '"not-the-current-version"'})
        css = client.get("/widget.css")

    assert first.status_code == 200
    assert first.headers["content-encoding"] == "gzip"
    cache_control = first.headers["cache-control"]
    assert "no-store" not in cache_control and "max-age=" in cache_control
    assert conditional.status_code == 304 and conditional.content == b""
    assert weak.status_code == 304
    assert stale.status_code == 200 and "AUTO-GENERATED FILE" in stale.text[:300]
    assert css.status_code == 200 and "no-store" not in css.headers["cache-control"]


def test_analytics_event_does_not_touch_the_session_store() -> None:
    class ForbiddenStore:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"analytics must not use the session store ({name})")

    with TestClient(app) as client:
        service = client.app.state.service
        real_store = service.session_store
        service.session_store = ForbiddenStore()
        try:
            response = client.post(
                "/api/widget/analytics",
                json={
                    "event": "card_shown",
                    "session_id": "analytics-only",
                    "surface": "page:home",
                    "funnel_stage": "top",
                    "interaction_count": 1,
                    "entity": {"type": "homepage", "id": None},
                    "config_version": "v1",
                    "content_version": "not_applicable",
                },
            )
        finally:
            service.session_store = real_store

    assert response.status_code == 200, response.text
