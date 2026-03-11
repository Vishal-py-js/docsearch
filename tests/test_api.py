"""
Test suite for the Document Search Service.

Runs fully in-process using in-memory backends — no external dependencies needed.
Run with: pytest tests/ -v
"""
import asyncio
import json
import pytest
from httpx import AsyncClient, ASGITransport

from app.main import app


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="session")
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


TENANT = "test-tenant-1"
HEADERS = {"X-Tenant-ID": TENANT}


class TestHealth:
    async def test_liveness(self, client):
        r = await client.get("/health/live")
        assert r.status_code == 200
        assert r.json()["status"] == "alive"

    async def test_full_health(self, client):
        r = await client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert data["status"] in ("healthy", "degraded")
        assert "dependencies" in data


class TestDocumentCRUD:
    async def test_index_document(self, client):
        payload = {
            "title": "Introduction to Distributed Systems",
            "content": "Distributed systems face challenges like network partitions, "
                       "clock skew, and partial failures. The CAP theorem states that "
                       "a distributed system cannot simultaneously guarantee consistency, "
                       "availability, and partition tolerance.",
            "metadata": {"author": "Alice", "category": "engineering"},
            "tags": ["distributed", "systems", "cap-theorem"]
        }
        r = await client.post("/documents", json=payload, headers=HEADERS)
        assert r.status_code == 201
        data = r.json()
        assert "id" in data
        assert data["tenant_id"] == TENANT
        return data["id"]

    async def test_get_document(self, client):
        # First index
        payload = {
            "title": "Redis Caching Patterns",
            "content": "Cache-aside, write-through, and write-behind are common patterns.",
            "metadata": {},
            "tags": ["redis", "caching"]
        }
        r = await client.post("/documents", json=payload, headers=HEADERS)
        doc_id = r.json()["id"]

        # Then retrieve
        r2 = await client.get(f"/documents/{doc_id}", headers=HEADERS)
        assert r2.status_code == 200
        data = r2.json()
        assert data["title"] == "Redis Caching Patterns"

    async def test_get_nonexistent_document(self, client):
        r = await client.get("/documents/nonexistent-id-xyz", headers=HEADERS)
        assert r.status_code == 404

    async def test_delete_document(self, client):
        payload = {
            "title": "To Be Deleted",
            "content": "This document will be deleted in the test.",
            "metadata": {},
            "tags": []
        }
        r = await client.post("/documents", json=payload, headers=HEADERS)
        doc_id = r.json()["id"]

        r_del = await client.delete(f"/documents/{doc_id}", headers=HEADERS)
        assert r_del.status_code == 200

        r_get = await client.get(f"/documents/{doc_id}", headers=HEADERS)
        assert r_get.status_code == 404

    async def test_tenant_isolation(self, client):
        """A document indexed by tenant A must not be visible to tenant B."""
        payload = {
            "title": "Secret Document",
            "content": "This belongs only to tenant A.",
            "metadata": {},
            "tags": []
        }
        r = await client.post("/documents", json=payload, headers={"X-Tenant-ID": "tenant-A"})
        doc_id = r.json()["id"]

        r2 = await client.get(f"/documents/{doc_id}", headers={"X-Tenant-ID": "tenant-B"})
        assert r2.status_code == 404


class TestSearch:
    async def test_basic_search(self, client):
        # Index some documents
        docs = [
            {
                "title": "Elasticsearch Deep Dive",
                "content": "Elasticsearch uses inverted indexes for fast full-text search. "
                           "The BM25 algorithm provides relevance ranking.",
                "metadata": {}, "tags": ["elasticsearch", "search"]
            },
            {
                "title": "Apache Kafka Architecture",
                "content": "Kafka is a distributed event streaming platform used for "
                           "high-throughput message queues and real-time pipelines.",
                "metadata": {}, "tags": ["kafka", "streaming"]
            },
        ]
        for doc in docs:
            await client.post("/documents", json=doc, headers=HEADERS)

        r = await client.get("/search?q=elasticsearch", headers=HEADERS)
        assert r.status_code == 200
        data = r.json()
        assert data["total_hits"] >= 1
        assert any("elasticsearch" in res["title"].lower() or
                   "elasticsearch" in res["content_snippet"].lower()
                   for res in data["results"])

    async def test_search_returns_timing(self, client):
        r = await client.get("/search?q=distributed", headers=HEADERS)
        assert r.status_code == 200
        assert "took_ms" in r.json()

    async def test_search_missing_tenant(self, client):
        r = await client.get("/search?q=test")
        assert r.status_code == 400

    async def test_search_pagination(self, client):
        r1 = await client.get("/search?q=the&page=1&page_size=2", headers=HEADERS)
        r2 = await client.get("/search?q=the&page=2&page_size=2", headers=HEADERS)
        assert r1.status_code == 200
        assert r2.status_code == 200

    async def test_search_caching(self, client):
        """Second identical search should return cached=True."""
        r1 = await client.get("/search?q=kafka+streaming", headers=HEADERS)
        r2 = await client.get("/search?q=kafka+streaming", headers=HEADERS)
        assert r1.status_code == 200
        assert r2.status_code == 200
        # Second request should be cache hit
        assert r2.json().get("cached") is True

    async def test_search_cache_invalidated_on_write(self, client):
        """Cache should be invalidated after indexing a new document."""
        # Warm cache
        await client.get("/search?q=microservices", headers=HEADERS)

        # Index new document
        await client.post("/documents", json={
            "title": "Microservices Best Practices",
            "content": "Microservices should be loosely coupled and independently deployable.",
            "metadata": {}, "tags": ["microservices"]
        }, headers=HEADERS)

        # Next search should be a cache miss
        r = await client.get("/search?q=microservices", headers=HEADERS)
        assert r.json().get("cached") is False


class TestRateLimiting:
    async def test_rate_limit_headers_present(self, client):
        r = await client.get("/search?q=test", headers={"X-Tenant-ID": "rl-test-tenant"})
        assert "X-RateLimit-Limit" in r.headers
        assert "X-RateLimit-Remaining" in r.headers


class TestInputValidation:
    async def test_empty_query_rejected(self, client):
        r = await client.get("/search?q=", headers=HEADERS)
        assert r.status_code == 422

    async def test_empty_title_rejected(self, client):
        r = await client.post("/documents", json={
            "title": "", "content": "some content", "metadata": {}, "tags": []
        }, headers=HEADERS)
        assert r.status_code == 422

    async def test_invalid_tenant_id_format(self, client):
        r = await client.get("/search?q=test", headers={"X-Tenant-ID": "bad tenant!@#"})
        assert r.status_code == 400
