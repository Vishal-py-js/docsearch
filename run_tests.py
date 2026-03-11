#!/usr/bin/env python3
"""
Standalone logic tests for Document Search Service core components.
Runs without any third-party dependencies — validates business logic only.

Usage: python3 run_tests.py
"""
import asyncio
import json
import sys
import time
import hashlib
from collections import OrderedDict
from typing import Optional, Dict, Any, List


# ── Inline the LRU Cache (copy of app/services/cache_service.py) ───────────

class LRUCache:
    def __init__(self, maxsize: int = 100):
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


# ── Inline the InMemorySearchBackend ──────────────────────────────────────

import uuid
from datetime import datetime, timezone

class InMemorySearchBackend:
    def __init__(self):
        self._store: Dict[str, Dict] = {}

    async def index_document(self, tenant_id: str, doc_id: str, doc: Dict) -> str:
        key = f"{tenant_id}:{doc_id}"
        self._store[key] = {**doc, "id": doc_id, "tenant_id": tenant_id}
        return doc_id

    async def get_document(self, tenant_id: str, doc_id: str) -> Optional[Dict]:
        return self._store.get(f"{tenant_id}:{doc_id}")

    async def delete_document(self, tenant_id: str, doc_id: str) -> bool:
        key = f"{tenant_id}:{doc_id}"
        if key in self._store:
            del self._store[key]
            return True
        return False

    async def search(self, tenant_id: str, query: str, page: int, page_size: int,
                     tags=None) -> Dict:
        q = query.lower()
        results = []
        for key, doc in self._store.items():
            if not key.startswith(f"{tenant_id}:"):
                continue
            if tags and not any(t in doc.get("tags", []) for t in tags):
                continue
            score = 0.0
            if q in doc.get("title", "").lower():
                score += 2.0
            if q in doc.get("content", "").lower():
                score += 1.0
            if score > 0:
                content = doc.get("content", "")
                idx = content.lower().find(q)
                start = max(0, idx - 50)
                snippet = ("..." if start > 0 else "") + content[start:start+200] + "..."
                results.append({
                    "id": doc["id"],
                    "tenant_id": tenant_id,
                    "title": doc.get("title", ""),
                    "content_snippet": snippet,
                    "metadata": doc.get("metadata", {}),
                    "tags": doc.get("tags", []),
                    "score": score,
                    "created_at": doc.get("created_at", datetime.now(timezone.utc).isoformat()),
                })
        results.sort(key=lambda x: x["score"], reverse=True)
        total = len(results)
        offset = (page - 1) * page_size
        return {"total": total, "results": results[offset:offset + page_size]}


# ── Test runner ────────────────────────────────────────────────────────────

PASS = "\033[92m✓\033[0m"
FAIL = "\033[91m✗\033[0m"
results = []

def assert_eq(label, actual, expected):
    if actual == expected:
        print(f"  {PASS} {label}")
        results.append(True)
    else:
        print(f"  {FAIL} {label}: expected {expected!r}, got {actual!r}")
        results.append(False)

def assert_true(label, condition):
    assert_eq(label, bool(condition), True)


async def test_lru_cache():
    print("\n[LRU Cache]")
    cache = LRUCache(maxsize=3)

    await cache.set("a", "1", ttl=60)
    await cache.set("b", "2", ttl=60)
    await cache.set("c", "3", ttl=60)
    assert_eq("get existing key", await cache.get("a"), "1")

    await cache.set("d", "4", ttl=60)  # Should evict LRU (b)
    assert_eq("evicted LRU item", await cache.get("b"), None)
    assert_eq("size after eviction", cache.size(), 3)

    await cache.set("ttl_key", "val", ttl=0)
    assert_eq("zero ttl no expiry", await cache.get("ttl_key"), "val")

    await cache.set("search:t1:abc", "r1")
    await cache.set("search:t1:def", "r2")
    await cache.set("search:t2:xyz", "r3")
    await cache.delete_pattern("search:t1:")
    assert_eq("pattern delete t1:abc", await cache.get("search:t1:abc"), None)
    assert_eq("pattern delete t1:def", await cache.get("search:t1:def"), None)
    assert_eq("pattern delete t2:xyz preserved", await cache.get("search:t2:xyz"), "r3")


async def test_in_memory_search():
    print("\n[InMemory Search Backend]")
    backend = InMemorySearchBackend()
    now = datetime.now(timezone.utc).isoformat()

    # Index documents for two tenants
    id1 = str(uuid.uuid4())
    id2 = str(uuid.uuid4())
    id3 = str(uuid.uuid4())

    await backend.index_document("tenant-a", id1, {
        "title": "Elasticsearch Guide",
        "content": "Elasticsearch uses inverted index for full-text search at scale.",
        "tags": ["search", "elasticsearch"],
        "metadata": {},
        "created_at": now,
    })
    await backend.index_document("tenant-a", id2, {
        "title": "Redis Caching",
        "content": "Redis supports various data structures including strings, hashes.",
        "tags": ["cache", "redis"],
        "metadata": {},
        "created_at": now,
    })
    await backend.index_document("tenant-b", id3, {
        "title": "Tenant B Secret",
        "content": "This should not appear in tenant-a searches.",
        "tags": [],
        "metadata": {},
        "created_at": now,
    })

    # Search
    r = await backend.search("tenant-a", "elasticsearch", page=1, page_size=10)
    assert_eq("search found result", r["total"], 1)
    assert_eq("correct doc returned", r["results"][0]["id"], id1)

    # Tenant isolation
    r2 = await backend.search("tenant-a", "secret", page=1, page_size=10)
    assert_eq("tenant isolation: no cross-tenant results", r2["total"], 0)

    # Title boost (title match scores higher than content-only match)
    r3 = await backend.search("tenant-a", "redis", page=1, page_size=10)
    assert_true("title match found", r3["total"] >= 1)
    assert_true("title match has score >= 2", r3["results"][0]["score"] >= 2.0)

    # Get document
    doc = await backend.get_document("tenant-a", id1)
    assert_eq("get document returns correct title", doc["title"], "Elasticsearch Guide")

    # Tenant isolation on get
    doc_b = await backend.get_document("tenant-a", id3)
    assert_eq("get cross-tenant document returns None", doc_b, None)

    # Delete
    deleted = await backend.delete_document("tenant-a", id2)
    assert_eq("delete returns True", deleted, True)
    doc_deleted = await backend.get_document("tenant-a", id2)
    assert_eq("deleted doc not retrievable", doc_deleted, None)

    # Delete nonexistent
    deleted2 = await backend.delete_document("tenant-a", "nonexistent")
    assert_eq("delete nonexistent returns False", deleted2, False)

    # Pagination
    for i in range(5):
        did = str(uuid.uuid4())
        await backend.index_document("tenant-page", did, {
            "title": f"Doc {i}",
            "content": "pagination test document content here",
            "tags": [], "metadata": {}, "created_at": now,
        })
    r_p1 = await backend.search("tenant-page", "pagination", page=1, page_size=2)
    r_p2 = await backend.search("tenant-page", "pagination", page=2, page_size=2)
    assert_eq("pagination page 1 size", len(r_p1["results"]), 2)
    assert_eq("pagination page 2 size", len(r_p2["results"]), 2)
    assert_true("no overlap between pages",
        r_p1["results"][0]["id"] != r_p2["results"][0]["id"])

    # Tag filtering
    id_tagged = str(uuid.uuid4())
    await backend.index_document("tenant-a", id_tagged, {
        "title": "Tagged Doc",
        "content": "This doc has specific tags for filter testing.",
        "tags": ["engineering", "backend"],
        "metadata": {}, "created_at": now,
    })
    r_tags = await backend.search("tenant-a", "filter testing", page=1, page_size=10,
                                  tags=["engineering"])
    assert_true("tag filter returns matching doc", r_tags["total"] >= 1)
    r_no_tags = await backend.search("tenant-a", "filter testing", page=1, page_size=10,
                                     tags=["frontend"])
    assert_eq("tag filter excludes non-matching", r_no_tags["total"], 0)


async def test_rate_limit_counter():
    print("\n[Rate Limit Counter (in-memory)]")
    cache = LRUCache(maxsize=500)

    # Simulate fixed-window counter
    window = 60
    tenant = "rl-test"

    bucket = int(time.time()) // window
    key = f"rl:{tenant}:{bucket}"

    for i in range(5):
        raw = await cache.get(key)
        count = (int(raw) if raw else 0) + 1
        await cache.set(key, str(count), ttl=window)

    final_raw = await cache.get(key)
    assert_eq("rate limit counter increments correctly", int(final_raw), 5)


async def test_cache_key_determinism():
    print("\n[Cache Key Determinism]")
    def search_key(tenant_id, query, page, page_size, tags=None, fuzzy=False):
        params = f"{query}:{page}:{page_size}:{sorted(tags or [])}:{fuzzy}"
        h = hashlib.sha256(params.encode()).hexdigest()[:16]
        return f"search:{tenant_id}:{h}"

    k1 = search_key("t1", "hello world", 1, 20, ["a", "b"])
    k2 = search_key("t1", "hello world", 1, 20, ["b", "a"])  # Tag order shouldn't matter
    k3 = search_key("t2", "hello world", 1, 20, ["a", "b"])  # Different tenant
    k4 = search_key("t1", "hello world", 2, 20, ["a", "b"])  # Different page

    assert_eq("same params produce same key", k1, k2)
    assert_true("different tenant produces different key", k1 != k3)
    assert_true("different page produces different key", k1 != k4)
    assert_true("key has correct prefix", k1.startswith("search:t1:"))


# ── Main ────────────────────────────────────────────────────────────────────

async def main():
    print("=" * 60)
    print("Document Search Service - Core Logic Tests")
    print("=" * 60)

    await test_lru_cache()
    await test_in_memory_search()
    await test_rate_limit_counter()
    await test_cache_key_determinism()

    passed = sum(results)
    total = len(results)
    print(f"\n{'=' * 60}")
    print(f"Results: {passed}/{total} passed", end="")
    if passed == total:
        print(" \033[92m✓ All tests passed\033[0m")
    else:
        print(f" \033[91m✗ {total - passed} failed\033[0m")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
