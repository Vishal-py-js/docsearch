# Distributed Document Search Service

Enterprise-grade multi-tenant document search with sub-500ms response times built with FastAPI.

## Quick Start

```bash
# Start all services (Elasticsearch + Redis + API)
docker compose up -d

# Wait for ES to be healthy (~30s), then:
curl http://localhost:8000/health

# Run sample requests
chmod +x scripts/sample_requests.sh
./scripts/sample_requests.sh
```

## Running Tests (no external dependencies required)

```bash
python3 run_tests.py        # 27 tests, core logic validation

# With pytest (requires: pip install fastapi httpx pytest pytest-asyncio):
pytest tests/ -v
```

## Project Structure

```
docsearch/
├── app/
│   ├── main.py                    # FastAPI app, middleware stack, lifespan
│   ├── routes/
│   │   ├── documents.py           # POST/GET/DELETE /documents
│   │   ├── search.py              # GET /search
│   │   └── health.py              # GET /health, /health/live, /health/ready
│   ├── services/
│   │   ├── elasticsearch_service.py  # Search engine (ES + in-memory fallback)
│   │   └── cache_service.py          # Two-tier LRU + Redis cache
│   ├── middleware/
│   │   ├── tenant.py              # X-Tenant-ID extraction + validation
│   │   └── rate_limiter.py        # Per-tenant fixed-window rate limiting
│   └── models/
│       └── schemas.py             # Pydantic request/response models
├── tests/
│   └── test_api.py                # Full integration test suite
├── docs/
│   └── ARCHITECTURE.md            # Design doc + production analysis
├── scripts/
│   └── sample_requests.sh         # curl-based API examples
├── run_tests.py                   # Standalone tests (no dependencies)
├── docker-compose.yml             # ES + Redis + API
├── Dockerfile
└── requirements.txt
```

## API Reference

| Method | Path | Description |
|---|---|---|
| POST | /upload | Upload a file and index its text |
| GET | /documents/{id} | Retrieve document by ID |
| DELETE | /documents/{id} | Remove a document |
| GET | /search | Full-text search |
| GET | /health | Full dependency status |
| GET | /health/live | Liveness probe |
| GET | /health/ready | Readiness probe |

## File Upload

Upload a file directly — text is extracted automatically before indexing:

```bash
# Upload a PDF
curl -X POST http://localhost:8000/upload \
  -H "X-Tenant-ID: my-company" \
  -F "file=@report.pdf"

# Upload a Word doc
curl -X POST http://localhost:8000/upload \
  -H "X-Tenant-ID: my-company" \
  -F "file=@notes.docx"

# Upload plain text or markdown
curl -X POST http://localhost:8000/upload \
  -H "X-Tenant-ID: my-company" \
  -F "file=@readme.md"
```

**Supported formats:** `.txt` `.md` `.pdf` `.docx` `.html` `.csv`  
**Max size:** 20MB (configurable via `MAX_UPLOAD_MB` env var)  
**Dependencies:** PDF extraction requires `pypdf`; DOCX requires `python-docx` (both in `requirements.txt`)

The endpoint extracts text, auto-generates a title from the filename, tags the document with its file type, and stores file metadata — then indexes it identically to `POST /documents`.

## Authentication

All requests require a tenant identifier (header or query param):

```bash
# Header (preferred)
curl -H "X-Tenant-ID: my-company" http://localhost:8000/search?q=hello

# Query param (dev convenience)
curl "http://localhost:8000/search?q=hello&tenant=my-company"
```

In production, `X-Tenant-ID` is replaced by JWT claims validated at the API Gateway.

## Key Design Decisions

**Multi-tenancy:** Shared Elasticsearch index with `routing=tenant_id`. Each tenant's
documents land on the same shard, ensuring queries never cross shard boundaries.
Tenant isolation enforced at 4 layers: JWT claims, ES routing, query filter, and
application-level ownership check.

**Caching:** Two-tier strategy. L1 = per-pod LRU (2000 entries, ~0.1ms). L2 = Redis
(shared, ~1ms). Cache miss = ES (~10-100ms). Write invalidation flushes all search
keys for the modified tenant. Fallback to L1-only if Redis is unavailable.

**Graceful degradation:** Elasticsearch and Redis unavailability are both handled —
the service falls back to in-memory backends rather than returning errors. Health
endpoints report degraded status so load balancers can route around broken pods.

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| ELASTICSEARCH_URL | http://elasticsearch:9200 | ES connection string |
| REDIS_URL | redis://redis:6379/0 | Redis connection string |
| RATE_LIMIT_REQUESTS | 1000 | Max requests per window per tenant |
| RATE_LIMIT_WINDOW | 60 | Rate limit window in seconds |

## Architecture Documentation

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for:
- Full system architecture diagram
- Data flow diagrams (indexing + search)
- Storage strategy rationale
- Production readiness analysis (scalability, resilience, security, observability)
- SLA analysis (99.95% availability)
- Engineering experience showcase
