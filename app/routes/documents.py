"""
Documents Router - CRUD endpoints for document management.
"""
import logging
from fastapi import APIRouter, Request, HTTPException, status
from fastapi.responses import JSONResponse

from app.models.schemas import DocumentCreate, DocumentResponse
from app.services.elasticsearch_service import es_service
from app.services.cache_service import cache_service

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("", status_code=status.HTTP_201_CREATED)
async def index_document(request: Request, doc: DocumentCreate):
    """
    Index a new document for the requesting tenant.

    The document is immediately searchable (ES refresh="wait_for").
    Any cached search results for this tenant are invalidated to prevent
    stale result sets.
    """
    tenant_id = request.state.tenant_id

    doc_id = await es_service.index_document(tenant_id, doc.model_dump())

    # Invalidate tenant's search cache on write
    await cache_service.invalidate_tenant_searches(tenant_id)

    logger.info(f"Indexed document id={doc_id} tenant={tenant_id}")
    return {"id": doc_id, "tenant_id": tenant_id, "message": "Document indexed successfully"}


@router.get("/{doc_id}")
async def get_document(doc_id: str, request: Request):
    """
    Retrieve a document by ID. Enforces tenant isolation — a tenant can
    only fetch their own documents.
    """
    tenant_id = request.state.tenant_id

    # Check document cache first
    cache_key = cache_service.document_key(tenant_id, doc_id)
    cached = await cache_service.get(cache_key)
    if cached:
        import json
        return JSONResponse(content=json.loads(cached), headers={"X-Cache": "HIT"})

    doc = await es_service.get_document(tenant_id, doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found for tenant '{tenant_id}'"
        )

    # Cache for 5 minutes
    import json
    await cache_service.set(cache_key, json.dumps(doc, default=str), ttl=cache_service.DOCUMENT_TTL)

    return JSONResponse(content=doc, headers={"X-Cache": "MISS"})


@router.delete("/{doc_id}", status_code=status.HTTP_200_OK)
async def delete_document(doc_id: str, request: Request):
    """
    Delete a document. Verifies tenant ownership before deletion.
    Invalidates both the document cache entry and all tenant search caches.
    """
    tenant_id = request.state.tenant_id

    deleted = await es_service.delete_document(tenant_id, doc_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found for tenant '{tenant_id}'"
        )

    # Invalidate caches
    await cache_service.delete(cache_service.document_key(tenant_id, doc_id))
    await cache_service.invalidate_tenant_searches(tenant_id)

    logger.info(f"Deleted document id={doc_id} tenant={tenant_id}")
    return {"id": doc_id, "message": "Document deleted successfully"}
