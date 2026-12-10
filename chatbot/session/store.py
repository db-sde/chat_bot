"""Redis-backed conversation state with a sliding in-process fallback."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import OrderedDict
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from config import Settings, get_settings

from .state import ConversationState

logger = logging.getLogger(__name__)


class SessionStore:
    """Persist session state in Redis and degrade safely to process memory.

    Redis keys and in-memory entries both use a sliding TTL: each successful read extends
    the lifetime. Once a configured Redis connection fails, this instance stays on the
    local fallback so a request does not alternate between two divergent state sources.
    """

    def __init__(
        self,
        redis_url: str | None = None,
        *,
        ttl_seconds: int | None = None,
        key_prefix: str | None = None,
        timeout_seconds: float | None = None,
        redis_client: Any | None = None,
        settings: Settings | None = None,
        memory_max_sessions: int = 10_000,
    ) -> None:
        config = settings or get_settings()
        self.ttl_seconds = ttl_seconds or config.session_ttl_seconds
        self.key_prefix = key_prefix if key_prefix is not None else config.redis_key_prefix
        self.timeout_seconds = timeout_seconds or config.redis_timeout_seconds
        # Insertion/recency ordered so the oldest entries can be evicted. Without a cap
        # the mirror grows with every session id a client ever sends (sessions that are
        # never read again are never expired), which is a slow memory leak and a cheap
        # way to exhaust the process.
        self._memory: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._memory_max = max(1, memory_max_sessions)
        self._memory_lock = asyncio.Lock()
        self._one_time_claims: set[str] = set()
        self._claim_lock = asyncio.Lock()
        self._redis_failed = False
        self._getex_unsupported = False
        self._owns_redis = redis_client is None

        effective_url = redis_url if redis_url is not None else config.redis_url
        if redis_client is not None:
            self._redis: Any | None = redis_client
        elif effective_url:
            self._redis = Redis.from_url(
                effective_url,
                decode_responses=True,
                socket_connect_timeout=self.timeout_seconds,
                socket_timeout=self.timeout_seconds,
            )
        else:
            self._redis = None

    @property
    def using_memory(self) -> bool:
        return self._redis is None or self._redis_failed

    def _key(self, session_id: str) -> str:
        return f"{self.key_prefix}{session_id}"

    def _claim_key(self, scope: str, identity: str) -> str:
        normalized_scope = re.sub(r"[^a-z0-9_-]+", "-", scope.casefold()).strip("-")
        digest = hashlib.sha256(identity.strip().casefold().encode("utf-8")).hexdigest()
        return f"{self.key_prefix}once:{normalized_scope or 'default'}:{digest}"

    async def claim_once(self, scope: str, identity: str) -> bool:
        """Atomically claim a privacy-safe one-time identity key.

        Redis provides cross-process enforcement. The same hashed key is kept in
        memory for local development and for the store's sticky degraded mode.
        """

        rendered = " ".join(str(identity or "").split())
        if not rendered:
            raise ValueError("one-time claim identity must not be blank")
        key = self._claim_key(scope, rendered)
        async with self._claim_lock:
            if key in self._one_time_claims:
                return False
            if not self.using_memory:
                try:
                    claimed = bool(await self._redis.set(key, "1", nx=True))
                except Exception as error:
                    self._fall_back("one-time claim", error)
                else:
                    if claimed:
                        self._one_time_claims.add(key)
                    return claimed
            self._one_time_claims.add(key)
            return True

    @staticmethod
    def _serialize(state: ConversationState) -> str:
        return state.model_dump_json()

    @staticmethod
    def _deserialize(raw: str | bytes) -> ConversationState:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return ConversationState.model_validate_json(raw)

    def _fall_back(self, operation: str, error: Exception) -> None:
        if not self._redis_failed:
            logger.warning(
                "Redis %s failed; using process-memory session storage: %s",
                operation,
                error,
            )
        self._redis_failed = True

    async def _memory_get(self, session_id: str) -> ConversationState | None:
        async with self._memory_lock:
            entry = self._memory.get(session_id)
            if entry is None:
                return None
            expires_at, raw = entry
            now = time.monotonic()
            if expires_at <= now:
                self._memory.pop(session_id, None)
                return None
            self._memory[session_id] = (now + self.ttl_seconds, raw)
            self._memory.move_to_end(session_id)
        try:
            return self._deserialize(raw)
        except Exception as error:
            logger.warning("Discarding invalid in-memory session %s: %s", session_id, error)
            async with self._memory_lock:
                self._memory.pop(session_id, None)
            return None

    async def _memory_set_raw(self, session_id: str, raw: str) -> None:
        """Store already-serialized state and enforce the memory bound."""

        async with self._memory_lock:
            now = time.monotonic()
            self._memory[session_id] = (now + self.ttl_seconds, raw)
            self._memory.move_to_end(session_id)
            # Drop expired entries first (oldest-first, so this stops at the first live
            # one), then evict least-recently-used entries beyond the cap.
            while self._memory:
                oldest_id, (expires_at, _) = next(iter(self._memory.items()))
                if expires_at > now and len(self._memory) <= self._memory_max:
                    break
                self._memory.pop(oldest_id, None)

    async def _memory_set(self, state: ConversationState) -> None:
        await self._memory_set_raw(state.session_id, self._serialize(state))

    async def _memory_delete(self, session_id: str) -> None:
        async with self._memory_lock:
            self._memory.pop(session_id, None)

    async def _read_and_touch(self, key: str) -> str | bytes | None:
        """Read a key and slide its TTL, in one Redis round trip when possible.

        ``GETEX`` needs Redis 6.2+ (and a client that exposes it). When it is not
        available this falls back to GET followed by EXPIRE. A failed TTL refresh is
        best-effort: the record was read successfully, so it is returned rather than
        discarded, while the store moves to its sticky memory fallback.
        """

        if not self._getex_unsupported:
            try:
                return await self._redis.getex(key, ex=self.ttl_seconds)
            except (ResponseError, AttributeError):
                self._getex_unsupported = True
        raw = await self._redis.get(key)
        if raw is not None:
            try:
                await self._redis.expire(key, self.ttl_seconds)
            except Exception as error:
                self._fall_back("TTL refresh", error)
        return raw

    async def get(self, session_id: str) -> ConversationState | None:
        """Return state and refresh its TTL; missing/corrupt data returns ``None``."""

        if not session_id:
            return None
        if not self.using_memory:
            try:
                key = self._key(session_id)
                raw = await self._read_and_touch(key)
            except Exception as error:
                self._fall_back("read", error)
            else:
                if raw is None:
                    await self._memory_delete(session_id)
                    return None
                try:
                    value = self._deserialize(raw)
                except Exception as error:
                    logger.warning("Discarding invalid Redis session %s: %s", session_id, error)
                    await self._memory_delete(session_id)
                    return None
                # Keep a warm mirror so an eventual Redis outage does not reset an
                # in-flight conversation on the first failed read. The raw payload is
                # reused as-is: re-serializing it would just repeat work.
                await self._memory_set_raw(
                    session_id, raw.decode("utf-8") if isinstance(raw, bytes) else raw
                )
                return value
        return await self._memory_get(session_id)

    async def get_or_create(self, session_id: str) -> ConversationState:
        state = await self.get(session_id)
        return state if state is not None else ConversationState(session_id=session_id)

    async def set(
        self,
        session_or_state: str | ConversationState,
        state: ConversationState | None = None,
    ) -> None:
        """Save state.

        Both ``set(state)`` and ``set(session_id, state)`` are supported. The latter guards
        against accidentally persisting a state under the wrong identifier.
        """

        if isinstance(session_or_state, ConversationState):
            value = session_or_state
        elif state is not None:
            value = state.model_copy(update={"session_id": session_or_state})
        else:
            raise TypeError("set() requires a ConversationState")

        raw = self._serialize(value)
        if not self.using_memory:
            try:
                await self._redis.set(self._key(value.session_id), raw, ex=self.ttl_seconds)
                await self._memory_set_raw(value.session_id, raw)
                return
            except Exception as error:
                self._fall_back("write", error)
        await self._memory_set_raw(value.session_id, raw)

    save = set

    async def delete(self, session_id: str) -> None:
        if not self.using_memory:
            try:
                await self._redis.delete(self._key(session_id))
            except Exception as error:
                self._fall_back("delete", error)
        await self._memory_delete(session_id)

    async def ping(self) -> bool:
        if self.using_memory:
            return False
        try:
            return bool(await self._redis.ping())
        except Exception as error:
            self._fall_back("health check", error)
            return False

    async def health(self) -> bool:
        """Return Redis reachability; ``False`` means memory fallback is active."""

        return await self.ping()

    async def close(self) -> None:
        if self._redis is not None and self._owns_redis:
            try:
                await self._redis.aclose()
            except Exception:
                logger.debug("Redis close failed", exc_info=True)

    async def __aenter__(self) -> SessionStore:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


class MemorySessionStore(SessionStore):
    """Explicit process-memory variant, useful for tests and local development."""

    def __init__(self, *, ttl_seconds: int = 30 * 60) -> None:
        super().__init__(
            redis_url=None,
            redis_client=None,
            ttl_seconds=ttl_seconds,
            settings=Settings(redis_url=None),
        )


RedisSessionStore = SessionStore
StateStore = SessionStore
