"""
Elasticsearch Service - Core search and indexing logic.

Design decisions:
- Per-tenant index aliases pointing to shared indices with routing keys
  for cost efficiency at scale, with option to migrate hot tenants to
  dedicated indices (index-per-tenant) as they grow.
- Custom analyzer with synonym support and edge-n-gram for autocomplete.
- Async client to avoid blocking the event loop under high concurrency.
"""
import logging
import os
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
import uuid

logger = logging.getLogger(__name__)

# Try to import the real elasticsearch client; fall back to a mock for local dev
try:
    from elasticsearch import AsyncElasticsearch, NotFoundError, ConnectionError as ESConnectionError
    ES_AVAILABLE = True
except ImportError:
    ES_AVAILABLE = False
    logger.warning("elasticsearch-py not installed – using in-memory mock")


INDEX_PREFIX = "docsearch"
INDEX_SETTINGS = {
    "settings": {
        "number_of_shards": 3,          # Horizontal split; tune per expected volume
        "number_of_replicas": 1,         # 1 replica = N+1 fault tolerance
        "refresh_interval": "1s",        # Near-real-time; increase to 30s for bulk ingest
        "analysis": {
            "analyzer": {
                "content_analyzer": {
                    "type": "custom",
                    "tokenizer": "standard",
                    "filter": ["lowercase", "stop", "snowball"]
                },
                "autocomplete_analyzer": {
                    "type": "custom",
                    "tokenizer": "standard",
                    "filter": ["lowercase", "edge_ngram_filter"]
                }
            },
            "filter": {
                "edge_ngram_filter": {
                    "type": "edge_ngram",
                    "min_gram": 2,
                    "max_gram": 20
                }
            }
        }
    },
    "mappings": {
        "properties": {
            "tenant_id":    {"type": "keyword"},          # Exact match, used for routing
            "title":        {"type": "text", "analyzer": "content_analyzer",
                             "fields": {"keyword": {"type": "keyword"}}},
            "content":      {"type": "text", "analyzer": "content_analyzer"},
            "tags":         {"type": "keyword"},
            "metadata":     {"type": "object", "dynamic": True},
            "word_count":   {"type": "integer"},
            "created_at":   {"type": "date"},
            "updated_at":   {"type": "date"},
        }
    }
}


class InMemorySearchBackend:
    """
    Lightweight in-memory backend used when Elasticsearch is unavailable.
    Supports basic full-text search via substring matching — sufficient for
    demo/testing; not for production.
    """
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
                     tags: Optional[List[str]] = None) -> Dict:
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
                # Simple snippet: first 200 chars around the match
                content = doc.get("content", "")
                idx = content.lower().find(q)
                start = max(0, idx - 50)
                snippet = ("..." if start > 0 else "") + content[start:start + 200] + "..."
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
        return {
            "total": total,
            "results": results[offset: offset + page_size]
        }

    async def health(self) -> Dict:
        return {"status": "healthy", "backend": "in-memory", "doc_count": len(self._store)}


class ElasticsearchService:
    """
    Production-grade Elasticsearch service.

    Multi-tenancy strategy: shared index with tenant_id routing.
    - Keeps operational overhead low (single index to manage, monitor, backup).
    - Tenant routing key ensures each tenant's documents land on the same shard,
      making tenant-scoped queries hit only one shard (fast + isolated I/O).
    - Large tenants can be migrated to dedicated indices via alias reindexing
      with zero downtime.
    """

    def __init__(self):
        self._client: Optional[Any] = None
        self._backend: Optional[InMemorySearchBackend] = None
        self._index = f"{INDEX_PREFIX}_documents"

    async def initialize(self):
        es_url = os.getenv("ELASTICSEARCH_URL", "http://elasticsearch:9200")
        if not ES_AVAILABLE:
            logger.info("Using in-memory search backend (ES not installed)")
            self._backend = InMemorySearchBackend()
            return

        try:
            self._client = AsyncElasticsearch(
                [es_url],
                retry_on_timeout=True,
                max_retries=3,
                request_timeout=5,
            )
            await self._client.ping()
            await self._ensure_index()
            logger.info(f"Connected to Elasticsearch at {es_url}")
        except Exception as e:
            logger.warning(f"Elasticsearch unavailable ({e}), falling back to in-memory backend")
            if self._client:
                await self._client.close()
                self._client = None
            self._backend = InMemorySearchBackend()

    async def _ensure_index(self):
        if not await self._client.indices.exists(index=self._index):
            await self._client.indices.create(index=self._index, body=INDEX_SETTINGS)
            logger.info(f"Created index: {self._index}")

    async def close(self):
        if self._client:
            await self._client.close()

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    async def index_document(self, tenant_id: str, doc: Dict) -> str:
        doc_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        payload = {
            **doc,
            "tenant_id": tenant_id,
            "word_count": len(doc.get("content", "").split()),
            "created_at": now,
            "updated_at": now,
        }

        if self._backend:
            return await self._backend.index_document(tenant_id, doc_id, payload)

        await self._client.index(
            index=self._index,
            id=doc_id,
            routing=tenant_id,   # Shard routing for tenant locality
            body=payload,
            refresh="wait_for",  # Consistency: visible in next search after ack
        )
        return doc_id

    async def get_document(self, tenant_id: str, doc_id: str) -> Optional[Dict]:
        if self._backend:
            return await self._backend.get_document(tenant_id, doc_id)

        try:
            resp = await self._client.get(
                index=self._index, id=doc_id, routing=tenant_id
            )
            doc = resp["_source"]
            if doc.get("tenant_id") != tenant_id:
                return None  # Tenant isolation check
            return {**doc, "id": doc_id}
        except Exception:
            return None

    async def delete_document(self, tenant_id: str, doc_id: str) -> bool:
        if self._backend:
            return await self._backend.delete_document(tenant_id, doc_id)

        try:
            # Fetch first to verify tenant ownership before deleting
            existing = await self.get_document(tenant_id, doc_id)
            if not existing:
                return False
            await self._client.delete(
                index=self._index, id=doc_id, routing=tenant_id, refresh="wait_for"
            )
            return True
        except Exception:
            return False

    async def search(
        self,
        tenant_id: str,
        query: str,
        page: int = 1,
        page_size: int = 20,
        tags: Optional[List[str]] = None,
        fuzzy: bool = False,
    ) -> Dict:
        if self._backend:
            return await self._backend.search(tenant_id, query, page, page_size, tags)

        must_clauses = [{"term": {"tenant_id": tenant_id}}]

        # Full-text query across title (boosted 3x) and content
        text_query = {
            "multi_match": {
                "query": query,
                "fields": ["title^3", "content"],
                "type": "best_fields",
                "fuzziness": "AUTO" if fuzzy else 0,
                "minimum_should_match": "75%",
            }
        }
        must_clauses.append(text_query)

        if tags:
            must_clauses.append({"terms": {"tags": tags}})

        es_query = {
            "from": (page - 1) * page_size,
            "size": page_size,
            "query": {"bool": {"must": must_clauses}},
            "highlight": {
                "fields": {
                    "title": {},
                    "content": {"fragment_size": 200, "number_of_fragments": 1}
                },
                "pre_tags": ["<em>"],
                "post_tags": ["</em>"]
            },
            "_source": ["title", "tenant_id", "metadata", "tags", "created_at", "word_count"],
        }

        resp = await self._client.search(
            index=self._index,
            routing=tenant_id,  # Only hit tenant's shards
            body=es_query,
        )

        results = []
        for hit in resp["hits"]["hits"]:
            src = hit["_source"]
            highlights = hit.get("highlight", {})
            snippet = (
                highlights.get("content", [src.get("content", "")[:200]])[0]
                or highlights.get("title", [""])[0]
            )
            results.append({
                "id": hit["_id"],
                "tenant_id": src.get("tenant_id"),
                "title": src.get("title", ""),
                "content_snippet": snippet,
                "metadata": src.get("metadata", {}),
                "tags": src.get("tags", []),
                "score": hit["_score"],
                "created_at": src.get("created_at"),
            })

        return {
            "total": resp["hits"]["total"]["value"],
            "results": results,
        }

    async def health(self) -> Dict:
        if self._backend:
            return await self._backend.health()
        try:
            info = await self._client.cluster.health()
            return {
                "status": info.get("status", "unknown"),
                "backend": "elasticsearch",
                "cluster_name": info.get("cluster_name"),
                "active_shards": info.get("active_shards"),
            }
        except Exception as e:
            return {"status": "unhealthy", "error": str(e)}


# Singleton
es_service = ElasticsearchService()
