#!/bin/bash
# ============================================================
# Sample API Requests - Document Search Service
# ============================================================
# Assumes service is running on localhost:8000
# Start with: docker compose up -d
# ============================================================

BASE="http://localhost:8000"
TENANT_A="acme-corp"
TENANT_B="globex-inc"

echo "==== Health Checks ===="
curl -s $BASE/health | python3 -m json.tool
curl -s $BASE/health/live
curl -s $BASE/health/ready

echo ""
echo "==== Index Documents (Tenant A) ===="

DOC1=$(curl -s -X POST "$BASE/documents" \
  -H "Content-Type: application/json" \
  -H "X-Tenant-ID: $TENANT_A" \
  -d '{
    "title": "Introduction to Elasticsearch",
    "content": "Elasticsearch is a distributed, RESTful search and analytics engine built on Apache Lucene. It uses inverted indexes and the BM25 scoring algorithm to deliver fast, relevant full-text search results at scale.",
    "metadata": {"author": "Alice Smith", "category": "Search", "version": "2.0"},
    "tags": ["elasticsearch", "search", "distributed"]
  }')
echo "$DOC1" | python3 -m json.tool
DOC1_ID=$(echo $DOC1 | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

DOC2=$(curl -s -X POST "$BASE/documents" \
  -H "Content-Type: application/json" \
  -H "X-Tenant-ID: $TENANT_A" \
  -d '{
    "title": "Redis Caching Patterns",
    "content": "Redis supports cache-aside, write-through, and write-behind patterns. For high-throughput systems, using Redis with LRU eviction and appropriate TTLs can dramatically reduce database load.",
    "metadata": {"author": "Bob Jones", "category": "Caching"},
    "tags": ["redis", "caching", "performance"]
  }')
DOC2_ID=$(echo $DOC2 | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
echo "Indexed doc2: $DOC2_ID"

curl -s -X POST "$BASE/documents" \
  -H "Content-Type: application/json" \
  -H "X-Tenant-ID: $TENANT_A" \
  -d '{
    "title": "Kafka Streaming Architecture",
    "content": "Apache Kafka is a distributed event streaming platform used for high-throughput, fault-tolerant, publish-subscribe messaging. Producers write to topics, consumers read from partitions.",
    "metadata": {"author": "Carol Davis", "category": "Streaming"},
    "tags": ["kafka", "streaming", "distributed"]
  }' | python3 -m json.tool

echo ""
echo "==== Index Document (Tenant B - isolation test) ===="
curl -s -X POST "$BASE/documents" \
  -H "Content-Type: application/json" \
  -H "X-Tenant-ID: $TENANT_B" \
  -d '{
    "title": "Tenant B Confidential Doc",
    "content": "This document is confidential to Tenant B and must never appear in Tenant A searches.",
    "metadata": {},
    "tags": ["confidential"]
  }' | python3 -m json.tool

echo ""
echo "==== Search (Tenant A) ===="

echo "--- Basic search ---"
curl -s "$BASE/search?q=elasticsearch&tenant=$TENANT_A" | python3 -m json.tool

echo "--- Fuzzy search (typo tolerance) ---"
curl -s "$BASE/search?q=elasicsearch&tenant=$TENANT_A&fuzzy=true" | python3 -m json.tool

echo "--- Tag-filtered search ---"
curl -s "$BASE/search?q=distributed&tenant=$TENANT_A&tags=kafka" | python3 -m json.tool

echo "--- Paginated search ---"
curl -s "$BASE/search?q=the&tenant=$TENANT_A&page=1&page_size=2" | python3 -m json.tool

echo "--- Cache hit (repeat query) ---"
curl -s "$BASE/search?q=elasticsearch&tenant=$TENANT_A" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(f'cached={d[\"cached\"]} took={d[\"took_ms\"]}ms hits={d[\"total_hits\"]}')
"

echo ""
echo "==== Tenant Isolation Check ===="
echo "--- Searching Tenant A for 'Confidential' (should return 0) ---"
curl -s "$BASE/search?q=Confidential&tenant=$TENANT_A" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(f'tenant_a hits for confidential doc: {d[\"total_hits\"]} (should be 0)')
"

echo ""
echo "==== Get Document ===="
curl -s "$BASE/documents/$DOC1_ID" \
  -H "X-Tenant-ID: $TENANT_A" | python3 -m json.tool

echo ""
echo "==== Cross-tenant document access (should 404) ===="
curl -s "$BASE/documents/$DOC1_ID" \
  -H "X-Tenant-ID: $TENANT_B" | python3 -m json.tool

echo ""
echo "==== Delete Document ===="
curl -s -X DELETE "$BASE/documents/$DOC2_ID" \
  -H "X-Tenant-ID: $TENANT_A" | python3 -m json.tool

# Confirm deletion
curl -s "$BASE/documents/$DOC2_ID" \
  -H "X-Tenant-ID: $TENANT_A" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(f'After delete, status: {d.get(\"detail\", \"found (unexpected!)\")}')"

echo ""
echo "==== Rate Limiting ===="
echo "--- Check rate limit headers ---"
curl -sI "$BASE/search?q=test&tenant=rate-test" | grep -i "x-ratelimit"

echo ""
echo "==== Error Cases ===="
echo "--- Missing tenant ---"
curl -s "$BASE/search?q=test" | python3 -m json.tool

echo "--- Invalid tenant format ---"
curl -s "$BASE/search?q=test" -H "X-Tenant-ID: bad tenant!!" | python3 -m json.tool

echo "--- Empty query ---"
curl -s "$BASE/search?q=&tenant=$TENANT_A" | python3 -m json.tool

echo ""
echo "==== File Upload ===="

echo "--- Upload a .txt file ---"
echo "This is a sample text file about distributed systems and fault tolerance." > /tmp/sample.txt
curl -s -X POST "$BASE/upload" \
  -H "X-Tenant-ID: $TENANT_A" \
  -F "file=@/tmp/sample.txt" | python3 -m json.tool

echo "--- Upload a .md file ---"
printf '# Architecture Notes\n\n## Caching Strategy\nWe use Redis for distributed caching with a 30 second TTL.\n' > /tmp/notes.md
curl -s -X POST "$BASE/upload" \
  -H "X-Tenant-ID: $TENANT_A" \
  -F "file=@/tmp/notes.md" | python3 -m json.tool

echo "--- Upload a .csv file ---"
printf 'name,role,department\nAlice,Engineer,Platform\nBob,Designer,Product\n' > /tmp/team.csv
curl -s -X POST "$BASE/upload" \
  -H "X-Tenant-ID: $TENANT_A" \
  -F "file=@/tmp/team.csv" | python3 -m json.tool

echo "--- Upload unsupported file type (should 415) ---"
echo "not a real image" > /tmp/image.jpg
curl -s -X POST "$BASE/upload" \
  -H "X-Tenant-ID: $TENANT_A" \
  -F "file=@/tmp/image.jpg" | python3 -m json.tool

echo "--- Search for uploaded content ---"
curl -s "$BASE/search?q=distributed+systems&tenant=$TENANT_A" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(f'hits={d[\"total_hits\"]} took={d[\"took_ms\"]}ms')
for r in d['results'][:3]:
    print(f'  - {r[\"title\"]} (score={r[\"score\"]:.2f})')
"
