"""
Data models for the Document Search Service.
"""
from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field, field_validator
import uuid


class DocumentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    content: str = Field(..., min_length=1)
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict)
    tags: Optional[List[str]] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v):
        return [tag.lower().strip() for tag in v if tag.strip()]


class DocumentResponse(BaseModel):
    id: str
    tenant_id: str
    title: str
    content: str
    metadata: Dict[str, Any]
    tags: List[str]
    created_at: datetime
    updated_at: datetime
    word_count: int


class SearchResult(BaseModel):
    id: str
    tenant_id: str
    title: str
    content_snippet: str  # Highlighted excerpt
    metadata: Dict[str, Any]
    tags: List[str]
    score: float
    created_at: datetime


class SearchResponse(BaseModel):
    query: str
    tenant_id: str
    total_hits: int
    page: int
    page_size: int
    results: List[SearchResult]
    took_ms: float
    cached: bool = False


class HealthStatus(BaseModel):
    status: str  # healthy | degraded | unhealthy
    version: str
    uptime_seconds: float
    dependencies: Dict[str, Dict[str, Any]]


class ErrorResponse(BaseModel):
    error: str
    detail: Optional[str] = None
    request_id: Optional[str] = None
