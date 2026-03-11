"""
Cache Service - Two-tier caching strategy.

Tier 1: In-process LRU cache (microsecond latency, bounded memory)
Tier 2: Redis (millisecond latency, shared across instances, survives restart)

Cache key strategy:
  search:{tenant_id}:{hash(query+params)} -> SearchResponse JSON
  doc:{tenant_id}:{doc_id}               -> DocumentResponse JSON

TTL strategy:
  Search results: 30s (balance freshness vs. performance)
  Document fetches: 300s (documents change less frequently)
  Rate limit counters: 60s rolling window

Invalidation:
  On document write/delete, we flush all search keys for that tenant.
  This is a broad invalidation — for higher cache efficiency, a tag-based
  invalidation pattern (store keys per tenant, invalidate selectively) could
  be implemented at the cost of more complexity.
"""
import asyncio
import hashlib
import json
import logging
import os
import time
from collections import OrderedDict
from typing import Optional, Any

logger = logging.getLogger(__name__)

try:
    import redis.asyncio as aioredis
    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False
    logger.warning("redis-py not installed – using in-memory cache only")


class LRUCache:
    """Thread-safe in-process LRU cache with TTL support."""

    def __init__(self, maxsize: int = 1000):
        self._cache: OrderedDict = OrderedDict()
        self._maxsize = maxsize
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Optional[str]:
        async with self._lock:
            if key not in self._cache:
                return None
            value, expiry = self._cache[key]
            if expiry and time.time() > expiry:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return value

    async def set(self, key: str, value: str, ttl: int = 60):
        async with self._lock:
            expiry = time.time() + ttl if ttl else None
            self._cache[key] = (value, expiry)
            self._cache.move_to_end(key)
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)

    async def delete(self, key: str):
        async with self._lock:
            self._cache.pop(key, None)

    async def delete_pattern(self, prefix: str):
        async with self._lock:
            keys = [k for k in self._cache if k.startswith(prefix)]
            for k in keys:
                del self._cache[k]

    def size(self) -> int:
        return len(self._cache)


class CacheService:
    """
    Two-tier cache: local LRU (L1) + Redis (L2).

    Read path:  L1 → L2 → source of truth
    Write path: invalidate L2 then L1
    """

    SEARCH_TTL = 30      # seconds
    DOCUMENT_TTL = 300   # seconds
    RATE_LIMIT_TTL = 60  # seconds

    def __init__(self):
        self._l1 = LRUCache(maxsize=2000)
        self._redis: Optional[Any] = None

    async def initialize(self):
        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        if not REDIS_AVAILABLE:
            logger.info("Using in-process LRU cache only (redis-py not installed)")
            return

        try:
            self._redis = aioredis.from_url(
                redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=1,
            )
            await self._redis.ping()
            logger.info(f"Connected to Redis at {redis_url}")
        except Exception as e:
            logger.warning(f"Redis unavailable ({e}), using in-memory cache only")
            self._redis = None

    async def close(self):
        if self._redis:
            await self._redis.aclose()

    # -------------------------------------------------------------------------
    # Generic get / set / delete
    # -------------------------------------------------------------------------

    async def get(self, key: str) -> Optional[str]:
        # L1 hit
        val = await self._l1.get(key)
        if val is not None:
            return val

        # L2 hit — also populate L1
        if self._redis:
            try:
                val = await self._redis.get(key)
                if val is not None:
                    ttl = await self._redis.ttl(key)
                    await self._l1.set(key, val, ttl=max(ttl, 1))
                    return val
            except Exception as e:
                logger.warning(f"Redis get failed: {e}")

        return None

    async def set(self, key: str, value: str, ttl: int = 60):
        await self._l1.set(key, value, ttl=ttl)
        if self._redis:
            try:
                await self._redis.setex(key, ttl, value)
            except Exception as e:
                logger.warning(f"Redis set failed: {e}")

    async def delete(self, key: str):
        await self._l1.delete(key)
        if self._redis:
            try:
                await self._redis.delete(key)
            except Exception as e:
                logger.warning(f"Redis delete failed: {e}")

    async def invalidate_tenant_searches(self, tenant_id: str):
        """Broad invalidation: flush all cached searches for a tenant."""
        prefix = f"search:{tenant_id}:"
        await self._l1.delete_pattern(prefix)
        if self._redis:
            try:
                # SCAN is non-blocking unlike KEYS
                async for key in self._redis.scan_iter(f"{prefix}*", count=100):
                    await self._redis.delete(key)
            except Exception as e:
                logger.warning(f"Redis scan/delete failed: {e}")

    # -------------------------------------------------------------------------
    # Domain helpers
    # -------------------------------------------------------------------------

    def search_key(self, tenant_id: str, query: str, page: int, page_size: int,
                   tags: Optional[list] = None, fuzzy: bool = False) -> str:
        params = f"{query}:{page}:{page_size}:{sorted(tags or [])}:{fuzzy}"
        h = hashlib.sha256(params.encode()).hexdigest()[:16]
        return f"search:{tenant_id}:{h}"

    def document_key(self, tenant_id: str, doc_id: str) -> str:
        return f"doc:{tenant_id}:{doc_id}"

    def rate_limit_key(self, tenant_id: str, window: int) -> str:
        bucket = int(time.time()) // window
        return f"rl:{tenant_id}:{bucket}"

    # -------------------------------------------------------------------------
    # Rate limiting (sliding window counter in Redis / in-memory fallback)
    # -------------------------------------------------------------------------

    async def increment_rate_limit(self, tenant_id: str, window: int = 60) -> int:
        key = self.rate_limit_key(tenant_id, window)
        if self._redis:
            try:
                pipe = self._redis.pipeline()
                pipe.incr(key)
                pipe.expire(key, window)
                results = await pipe.execute()
                return results[0]
            except Exception:
                pass
        # Fallback: use L1
        raw = await self._l1.get(key)
        count = (int(raw) if raw else 0) + 1
        await self._l1.set(key, str(count), ttl=window)
        return count

    async def health(self) -> dict:
        status = {"l1_size": self._l1.size(), "redis": "disconnected"}
        if self._redis:
            try:
                await self._redis.ping()
                info = await self._redis.info("memory")
                status["redis"] = "healthy"
                status["redis_used_memory"] = info.get("used_memory_human")
            except Exception as e:
                status["redis"] = f"unhealthy: {e}"
        return status


# Singleton
cache_service = CacheService()
