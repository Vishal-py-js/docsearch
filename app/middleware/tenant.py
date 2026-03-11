"""
Tenant Middleware - Extracts and validates tenant identity from each request.

Strategy: Header-based tenancy (X-Tenant-ID).
- Simple and explicit: no URL path pollution, works with all HTTP methods.
- In production, this would be replaced by JWT claims extraction so the
  tenant ID is cryptographically verified (not just header-trusted).

Paths that are exempt from tenant requirement: /health, /docs, /, /openapi.json
"""
import logging
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)

EXEMPT_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc"}


class TenantMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in EXEMPT_PATHS or request.url.path.startswith("/docs"):
            return await call_next(request)

        tenant_id = (
            request.headers.get("X-Tenant-ID")
            or request.query_params.get("tenant")
        )

        if not tenant_id:
            return JSONResponse(
                status_code=400,
                content={
                    "error": "Missing tenant identifier",
                    "detail": "Provide X-Tenant-ID header or ?tenant= query param"
                }
            )

        # Sanitize: alphanumeric + hyphens only, max 64 chars
        sanitized = "".join(c for c in tenant_id if c.isalnum() or c == "-")[:64]
        if sanitized != tenant_id:
            return JSONResponse(
                status_code=400,
                content={"error": "Invalid tenant ID format"}
            )

        request.state.tenant_id = sanitized
        return await call_next(request)
