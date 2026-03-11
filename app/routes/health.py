"""
Health Check Router - Liveness and readiness probes.

/health/live  - Liveness: is the process alive? (Kubernetes liveness probe)
/health/ready - Readiness: can we serve traffic? (Kubernetes readiness probe)
/health       - Full dependency status (for monitoring dashboards)
"""
import time
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.services.elasticsearch_service import es_service
from app.services.cache_service import cache_service

router = APIRouter()
_start_time = time.time()


@router.get("/health/live")
async def liveness():
    """Kubernetes liveness probe — always 200 if the process is running."""
    return {"status": "alive"}


@router.get("/health/ready")
async def readiness():
    """
    Readiness probe — returns 503 if critical dependencies are down.
    Used by load balancers to stop sending traffic to degraded instances.
    """
    es_health = await es_service.health()
    es_ok = es_health.get("status") not in ("unhealthy", "red")

    status_code = 200 if es_ok else 503
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ready" if es_ok else "not_ready",
            "elasticsearch": es_health.get("status"),
        }
    )


@router.get("/health")
async def health():
    """
    Full health report including all dependency statuses.
    Used by ops dashboards and alerting.
    """
    es_health = await es_service.health()
    cache_health = await cache_service.health()

    all_healthy = (
        es_health.get("status") not in ("unhealthy", "red")
        and "unhealthy" not in str(cache_health.get("redis", ""))
    )

    return {
        "status": "healthy" if all_healthy else "degraded",
        "version": "1.0.0",
        "uptime_seconds": round(time.time() - _start_time, 1),
        "dependencies": {
            "elasticsearch": es_health,
            "cache": cache_health,
        }
    }
