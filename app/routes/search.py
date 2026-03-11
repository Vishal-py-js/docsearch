"""
Search Router - Full-text search endpoint with caching, pagination, and fuzzy support.
"""
import json
import logging
import time
from typing import Optional, List

from fastapi import APIRouter, Request, Query
from fastapi.responses import JSONResponse

from app.services.elasticsearch_service import es_service
from app.services.cache_service import cache_service

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/search")
async def search_documents(
    request: Request,
    q: str = Query(..., min_length=1, max_length=500, description="Search query"),
    page: int = Query(1, ge=1, le=1000, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Results per page"),
    tags: Optional[List[str]] = Query(None, description="Filter by tags"),
    fuzzy: bool = Query(False, description="Enable fuzzy/typo-tolerant matching"),
):
    """
    Full-text search across tenant's documents.

    Features:
    - BM25 relevance ranking via Elasticsearch (title boosted 3x over content)
    - Highlighted snippets showing query match in context
    - Optional fuzzy matching (Levenshtein distance, AUTO threshold)
    - Tag-based pre-filtering
    - Results cached 30s per (tenant, query, params) combination
    - Cache bypass detectable via X-Cache response header

    Performance target: p95 < 500ms (cached: ~1ms, uncached: ~50-100ms)
    """
    tenant_id = request.state.tenant_id
    start_time = time.time()

    cache_key = cache_service.search_key(tenant_id, q, page, page_size, tags, fuzzy)

    # Cache hit path (target: < 5ms)
    cached = await cache_service.get(cache_key)
    if cached:
        result = json.loads(cached)
        result["cached"] = True
        result["took_ms"] = (time.time() - start_time) * 1000
        return JSONResponse(content=result, headers={"X-Cache": "HIT"})

    # Cache miss — query ES
    raw = await es_service.search(
        tenant_id=tenant_id,
        query=q,
        page=page,
        page_size=page_size,
        tags=tags,
        fuzzy=fuzzy,
    )

    took_ms = (time.time() - start_time) * 1000

    response_data = {
        "query": q,
        "tenant_id": tenant_id,
        "total_hits": raw["total"],
        "page": page,
        "page_size": page_size,
        "results": raw["results"],
        "took_ms": round(took_ms, 2),
        "cached": False,
    }

    # Cache result (30s TTL)
    serialized = json.dumps(response_data, default=str)
    await cache_service.set(cache_key, serialized, ttl=cache_service.SEARCH_TTL)

    logger.info(
        f"Search tenant={tenant_id} q={q!r} hits={raw['total']} "
        f"page={page} took={took_ms:.1f}ms"
    )

    return JSONResponse(content=response_data, headers={"X-Cache": "MISS"})
