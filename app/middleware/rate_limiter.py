"""
Rate Limiting Middleware - Per-tenant sliding window rate limiter.

Defaults: 1000 requests / 60 seconds per tenant.
Configurable via environment variables RATE_LIMIT_REQUESTS and RATE_LIMIT_WINDOW.

In production:
- Limits would be tier-based (free: 100/min, pro: 10k/min, enterprise: unlimited).
- Redis sorted-set sliding window for precise rate limiting across instances.
- Here we use a simpler fixed-window counter backed by the cache service.
"""
import logging
import os
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.services.cache_service import cache_service

logger = logging.getLogger(__name__)

RATE_LIMIT = int(os.getenv("RATE_LIMIT_REQUESTS", "1000"))
WINDOW = int(os.getenv("RATE_LIMIT_WINDOW", "60"))
EXEMPT_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc"}


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in EXEMPT_PATHS:
            return await call_next(request)

        tenant_id = (
            request.headers.get("X-Tenant-ID")
            or request.query_params.get("tenant")
            or "anonymous"
        )

        count = await cache_service.increment_rate_limit(tenant_id, WINDOW)

        if count > RATE_LIMIT:
            logger.warning(f"Rate limit exceeded for tenant={tenant_id} count={count}")
            return JSONResponse(
                status_code=429,
                content={
                    "error": "Rate limit exceeded",
                    "detail": f"Max {RATE_LIMIT} requests per {WINDOW}s per tenant",
                    "retry_after": WINDOW,
                },
                headers={"Retry-After": str(WINDOW)}
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(RATE_LIMIT)
        response.headers["X-RateLimit-Remaining"] = str(max(0, RATE_LIMIT - count))
        return response
