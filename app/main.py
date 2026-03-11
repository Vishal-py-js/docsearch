"""
Distributed Document Search Service - Main Application Entry Point
"""
import time
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.routes import documents, search, health, upload
from app.middleware.rate_limiter import RateLimitMiddleware
from app.middleware.tenant import TenantMiddleware
from app.services.elasticsearch_service import es_service
from app.services.cache_service import cache_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown lifecycle management."""
    logger.info("Starting Distributed Document Search Service...")
    await es_service.initialize()
    await cache_service.initialize()
    logger.info("All services initialized successfully")
    yield
    logger.info("Shutting down services...")
    await es_service.close()
    await cache_service.close()


app = FastAPI(
    title="Distributed Document Search Service",
    description="Enterprise-grade multi-tenant document search with sub-500ms response times",
    version="1.0.0",
    lifespan=lifespan,
)

# Middleware (order matters - outermost runs first on request, last on response)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(TenantMiddleware)


@app.middleware("http")
async def add_request_timing(request: Request, call_next):
    """Track request latency for observability."""
    start = time.time()
    response = await call_next(request)
    duration_ms = (time.time() - start) * 1000
    response.headers["X-Response-Time-Ms"] = f"{duration_ms:.2f}"
    logger.info(
        f"{request.method} {request.url.path} "
        f"status={response.status_code} duration={duration_ms:.1f}ms"
    )
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error", "detail": str(exc)}
    )


# Routers — upload lives at /upload (separate prefix) to avoid
# collision with /documents/{id} wildcard route
app.include_router(upload.router, prefix="", tags=["documents"])
app.include_router(documents.router, prefix="/documents", tags=["documents"])
app.include_router(search.router, tags=["search"])
app.include_router(health.router, tags=["health"])


@app.get("/")
async def root():
    return {
        "service": "Distributed Document Search Service",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health"
    }
