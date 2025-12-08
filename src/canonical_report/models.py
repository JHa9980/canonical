"""Shared data models for the canonical report pipeline."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class Location(BaseModel):
    """Location of a block inside a document for traceability."""

    slide: Optional[int] = None
    shape_index: Optional[int] = None
    sheet: Optional[str] = None
    cell_range: Optional[str] = None
    paragraph_index: Optional[int] = None
    page: Optional[int] = None
    note: Optional[str] = None


class RawBlock(BaseModel):
    source_id: str
    file_type: str
    block_id: str
    block_type: str  # e.g. text, table
    text: Optional[str] = None
    rows: Optional[List[List[Any]]] = None
    location: Optional[Location] = None
    context: Dict[str, Any] = Field(default_factory=dict)


class TaggedBlock(BaseModel):
    block_id: str
    source_id: str | None = None
    tags: List[str]
    confidence: float


class SectionPayload(BaseModel):
    section: str
    schema_version: str
    data: Dict[str, Any]
    source_id: Optional[str] = None
    provenance: List[str]
    extraction_notes: Optional[str] = None


class ConsistencyDiff(BaseModel):
    field: str
    values: Dict[str, Any]
    unit_mismatch: bool = False
    suggested_value: Optional[Any] = None
    rationale: Optional[str] = None


class ConsistencyResult(BaseModel):
    status: str  # CONSISTENT | INCONSISTENT | PARTIAL
    diffs: List[ConsistencyDiff]


class CanonicalRecord(BaseModel):
    product_id: Optional[str] = None
    schema_version: str
    fields: Dict[str, Any]
    provenance: Dict[str, List[str]] = Field(default_factory=dict)
    resolution_policy: str = "unspecified"


class TaggingPrompt(BaseModel):
    block_id: str
    prompt: str


class ExtractionPrompt(BaseModel):
    section: str
    block_ids: List[str]
    prompt: str
