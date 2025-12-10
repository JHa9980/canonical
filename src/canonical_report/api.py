from __future__ import annotations

import os
from typing import List, Optional

from fastapi import FastAPI, Body
from pydantic import BaseModel
from dotenv import load_dotenv
from openai import OpenAI

from .pipeline import (
    extract_per_file,
    check_consistency,
    merge_canonical,
    map_fields_with_llm,
    apply_field_mapping,
)
from .structuring import load_section_schemas
from . import reporting
import json

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI(title="Canonical Report API", version="1.0.0")


@app.get("/health")
def health() -> dict:
    """Lightweight liveness endpoint for Kubernetes probes."""
    return {"status": "ok"}


def gpt_json(prompt: str) -> str:
    resp = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": "You are a careful extraction assistant. Reply ONLY with valid JSON."},
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    return resp.choices[0].message.content


class ExtractRequest(BaseModel):
    file_paths: List[str] = []
    schemas_path: str = "configs/sections.yaml"


class ConsistencyRequest(BaseModel):
    per_source_fields: dict
    per_source_provenance: dict
    schemas_path: str = "configs/sections.yaml"
    tolerance: Optional[dict] = None
    priority: Optional[List[str]] = None


extract_example_response = {
    "per_source_fields": {
        "lemon_product_base.docx": {"제품명": "레몬탄산음료 베이스"},
        "product_data.xlsx": {"제품명": "Lemon Sparkling Drink"},
    },
    "per_source_provenance": {
        "lemon_product_base.docx": {"제품명": ["lemon_product_base.docx:paragraph_1"]},
        "product_data.xlsx": {"제품명": ["product_data.xlsx:sheet_제품COA_기본정보"]},
    },
}

consistency_example_response = {
    "mapping": {"제품명": ["lemon_product_base.docx.제품명", "product_data.xlsx.제품명"]},
    "consistency": {
        "status": "INCONSISTENT",
        "diffs": [
            {
                "field": "제품명",
                "values": {
                    "lemon_product_base.docx": "레몬탄산음료 베이스",
                    "product_data.xlsx": "Lemon Sparkling Drink",
                },
                "unit_mismatch": False,
                "suggested_value": "레몬탄산음료 베이스",
                "rationale": "Chose majority/most frequent value across sources.",
            }
        ],
    },
}

canonical_example_response = {
    "mapping": {"제품명": ["lemon_product_base.docx.제품명", "product_data.xlsx.제품명"]},
    "consistency": consistency_example_response["consistency"],
    "canonical": {
        "product_id": None,
        "schema_version": "v1",
        "fields": {
            "제품명": "레몬탄산음료 베이스",
            "배치번호": "L250101A-EU",
            "제조일자": "2025-01-01",
            "유통기한": "2026-01-01",
        },
        "provenance": {
            "제품명": ["lemon_product_base.docx:paragraph_1"],
            "배치번호": [
                "product_data.xlsx:sheet_제품COA_기본정보",
                "product_data.xlsx:sheet_제품규격서_기본정보",
            ],
            "제조일자": [
                "product_data.xlsx:sheet_제품COA_기본정보",
                "product_data.xlsx:sheet_제품규격서_기본정보",
            ],
            "유통기한": [
                "product_data.xlsx:sheet_제품COA_기본정보",
                "product_data.xlsx:sheet_제품규격서_기본정보",
            ],
        },
        "resolution_policy": "best_effort",
    },
    "field_tags": {"제품명": ["일반 정보"]},
    "pdf_report": "outputs/temp/report_20251209_ab12cd34.pdf",
    "pdf_error": None,
}


@app.post(
    "/extract",
    responses={200: {"description": "per-source extraction result", "content": {"application/json": {"example": extract_example_response}}}},
)
def api_extract(
    req: ExtractRequest = Body(
        ...,
        example={
            "file_paths": [],
            "schemas_path": "configs/sections.yaml",
        },
    )
):
    # default to samples folder if no file_paths provided
    file_paths = req.file_paths
    if not file_paths:
        import glob
        from pathlib import Path
        sample_dir = Path(__file__).resolve().parent.parent.parent / "samples"
        file_paths = [
            str(p)
            for p in sample_dir.iterdir()
            if p.is_file()
            and not p.name.startswith("~$")
            and p.suffix.lower() in {".pptx", ".ppt", ".xlsx", ".xlsm", ".xls", ".docx"}
        ]
    extracted = extract_per_file(
        file_paths=file_paths,
        schemas_path=req.schemas_path,
        tagging_llm=gpt_json,
        extraction_llm=gpt_json,
    )
    # return per-source view only (same shape as extracted_*.json)
    return {
        "per_source_fields": extracted["per_source_fields"],
        "per_source_provenance": extracted["per_source_provenance"],
    }


@app.post(
    "/consistency",
    responses={200: {"description": "field mapping and consistency diffs", "content": {"application/json": {"example": consistency_example_response}}}},
)
def api_consistency(
    req: ConsistencyRequest = Body(
        ...,
        example={
            "per_source_fields": {
                "a.docx": {"제품명": "레몬탄산음료 베이스"},
                "product_data.xlsx": {"제품명": "Lemon Sparkling Drink"},
            },
            "per_source_provenance": {
                "a.docx": {"제품명": ["a.docx:paragraph_1"]},
                "product_data.xlsx": {"제품명": ["product_data.xlsx:sheet_제품COA_기본정보"]},
            },
            "schemas_path": "configs/sections.yaml",
            "tolerance": {},
            "priority": [],
        },
    )
):
    schemas = load_section_schemas(req.schemas_path)
    psf = req.per_source_fields or {}
    psp = req.per_source_provenance or {}

    mapping_full = map_fields_with_llm(psf, schemas, gpt_json)
    mapping_filtered = _filter_mapping_multiple_sources(mapping_full)
    mapped_fields, mapped_prov = apply_field_mapping(psf, psp, mapping_full)
    consistency_main = check_consistency(mapped_fields, tolerance=req.tolerance, priority=req.priority)
    # ensure all mapped aliases get compared, even if apply_field_mapping missed something
    mapping_records = _build_mapping_records(psf, mapping_filtered)
    consistency_mapped = check_consistency(mapping_records, tolerance=req.tolerance, priority=req.priority)
    # also compare identical field names across sources
    common_records = _build_common_field_records(psf)
    consistency_common = check_consistency(common_records, tolerance=req.tolerance, priority=req.priority)
    consistency = _merge_consistency(consistency_main, consistency_mapped, consistency_common)
    return {
        "mapping": mapping_filtered,
        "consistency": consistency.model_dump(),
    }


@app.post(
    "/canonical",
    responses={200: {"description": "canonical record with tags and PDF path", "content": {"application/json": {"example": canonical_example_response}}}},
)
def api_canonical(
    req: ConsistencyRequest = Body(
        ...,
        example={
            "per_source_fields": {
                "a.docx": {"제품명": "레몬탄산음료 베이스"},
                "product_data.xlsx": {"제품명": "Lemon Sparkling Drink"},
            },
            "per_source_provenance": {
                "a.docx": {"제품명": ["a.docx:paragraph_1"]},
                "product_data.xlsx": {"제품명": ["product_data.xlsx:sheet_제품COA_기본정보"]},
            },
            "schemas_path": "configs/sections.yaml",
            "tolerance": {},
            "priority": [],
        },
    )
):
    schemas = load_section_schemas(req.schemas_path)
    psf = req.per_source_fields or {}
    psp = req.per_source_provenance or {}

    mapping_full = map_fields_with_llm(psf, schemas, gpt_json)
    mapping_filtered = _filter_mapping_multiple_sources(mapping_full)
    mapped_fields, mapped_prov = apply_field_mapping(psf, psp, mapping_full)
    consistency_main = check_consistency(mapped_fields, tolerance=req.tolerance, priority=req.priority)
    mapping_records = _build_mapping_records(psf, mapping_filtered)
    consistency_mapped = check_consistency(mapping_records, tolerance=req.tolerance, priority=req.priority)
    common_records = _build_common_field_records(psf)
    consistency_common = check_consistency(common_records, tolerance=req.tolerance, priority=req.priority)
    consistency = _merge_consistency(consistency_main, consistency_mapped, consistency_common)
    # canonical은 매핑/공통 필드까지 합쳐 더 많은 값 채우기 (provenance는 매핑된 것만 유지)
    merged_records, merged_prov = _merge_records_with_prov(
        psf,
        psp,
        mapped_fields,
        mapped_prov,
        mapping_records,
        common_records,
    )

    canonical = merge_canonical(merged_records, provenance_map=merged_prov, tolerance=req.tolerance, priority=req.priority)
    # LLM 기반 태그 부여
    field_tags = _llm_tag_fields(canonical.fields, gpt_json)

    # PDF 보고서 생성 (outputs/report_YYYYMMDD_HHMMSS.pdf)
    pdf_path = None
    pdf_error = None
    try:
        from pathlib import Path
        from datetime import datetime

        outputs_dir = Path(__file__).resolve().parent.parent.parent / "outputs" / "temp"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        import uuid
        pdf_path = outputs_dir / f"report_{ts}_{uuid.uuid4().hex[:8]}.pdf"
        reporting.render_pdf_report(consistency, canonical, str(pdf_path), field_tags)
    except Exception as e:
        pdf_path = None
        pdf_error = str(e)

    return {
        "mapping": mapping_filtered,
        "consistency": consistency.model_dump(),
        "canonical": canonical.model_dump(),
        "field_tags": field_tags,
        "pdf_report": str(pdf_path) if pdf_path else None,
        "pdf_error": pdf_error,
    }


def _build_comparisons(mapped_fields: dict, mapped_prov: dict):
    comps = []
    for src, fields in mapped_fields.items():
        for field, val in fields.items():
            comps.append(
                {
                    "canonical_field": field,
                    "source": src,
                    "value": val,
                    "provenance": mapped_prov.get(src, {}).get(field, []),
                }
            )
    return comps


def _build_mapping_records(per_source_fields: dict, mapping: dict) -> dict:
    records = {}
    for canonical, aliases in mapping.items():
        for alias in aliases:
            if "." not in alias:
                continue
            src, fld = alias.split(".", 1)
            if src not in per_source_fields:
                continue
            if fld not in per_source_fields[src]:
                continue
            records.setdefault(src, {})[canonical] = per_source_fields[src][fld]
    return records


def _build_common_field_records(per_source_fields: dict) -> dict:
    """
    Build records for fields that share the same name across 2+ sources.
    """
    field_sources = {}
    for src, fields in per_source_fields.items():
        for f in fields.keys():
            field_sources.setdefault(f, set()).add(src)
    commons = {f for f, srcs in field_sources.items() if len(srcs) >= 2}
    records = {}
    for src, fields in per_source_fields.items():
        for f in commons:
            if f in fields:
                records.setdefault(src, {})[f] = fields[f]
    return records


def _merge_records_with_prov(
    psf: dict,
    psp: dict,
    mapped_fields: dict,
    mapped_prov: dict,
    mapping_records: dict,
    common_records: dict,
) -> tuple[dict, dict]:
    """
    Merge all sources of fields so canonical can be as full as possible.
    Priority: per_source_fields base -> mapped_fields -> mapping_records -> common_records.
    Provenance: start from per_source_provenance, then mapped_prov overrides for mapped keys.
    """
    merged = {}
    merged_prov = {src: {k: v[:] for k, v in prov.items()} for src, prov in psp.items()}

    # base: raw per-source fields
    for src, fields in psf.items():
        merged[src] = fields.copy()

    # overlay mapped fields (canonical keys)
    for src, fields in mapped_fields.items():
        merged.setdefault(src, {}).update(fields)
        if src in mapped_prov:
            merged_prov.setdefault(src, {}).update(mapped_prov[src])

    # overlay mapping_records (LLM mapping)
    for src, fields in mapping_records.items():
        for k, v in fields.items():
            merged.setdefault(src, {}).setdefault(k, v)

    # overlay common field records
    for src, fields in common_records.items():
        for k, v in fields.items():
            merged.setdefault(src, {}).setdefault(k, v)

    return merged, merged_prov


def _merge_consistency(*results):
    by_field = {}
    for res in results:
        for d in res.diffs:
            if d.field not in by_field:
                by_field[d.field] = d
    merged_diffs = list(by_field.values())
    status = "CONSISTENT" if not merged_diffs else "INCONSISTENT"
    from .models import ConsistencyResult

    return ConsistencyResult(status=status, diffs=merged_diffs)


def _llm_tag_fields(fields: dict, llm_fn) -> dict:
    """
    Use LLM to suggest tags for each canonical field (restricted to allowed tags).
    If value is list-of-dict, tag per-row by identifier when available.
    """
    def _effective(v):
        if v is None:
            return False
        if isinstance(v, (list, dict)) and len(v) == 0:
            return False
        return True

    fields = {k: v for k, v in fields.items() if _effective(v)}
    if not fields:
        return {}
    allowed_tags = ["일반 정보", "영양·단위", "알레르겐", "첨가물·코드", "표기·기한", "원산지·공장"]
    # split into simple fields vs list-of-dict fields
    simple_fields = {k: v for k, v in fields.items() if not (isinstance(v, list) and all(isinstance(x, dict) for x in v))}
    row_fields = {k: v for k, v in fields.items() if isinstance(v, list) and all(isinstance(x, dict) for x in v)}

    tagged = {}

    # simple field tagging
    if simple_fields:
        prompt = (
            "You are tagging food label fields for compliance. "
            f"Allowed tags (only use these): {', '.join(allowed_tags)}. "
            "For each field, return an array of tags from the allowed list. "
            "Respond strictly as JSON object: {field: [tags...]}. "
            "Fields:\n"
            f"{json.dumps(simple_fields, ensure_ascii=False, indent=2)}"
        )
        try:
            resp = llm_fn(prompt)
            data = json.loads(resp)
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(v, list):
                        tags = [t for i, t in enumerate(v) if isinstance(t, str) and t in allowed_tags and t not in v[:i]]
                        tagged[k] = tags
        except Exception:
            pass

    # row-level tagging for list-of-dict fields
    for field, rows in row_fields.items():
        prompt = (
            "You are tagging ingredient/spec rows for compliance. "
            f"Allowed tags (only use these): {', '.join(allowed_tags)}. "
            "For each row, return an array of tags from the allowed list. "
            "Respond strictly as JSON object: {identifier: [tags...]}, where identifier can be any unique key from the row (e.g., 원료코드_내부 or CAS_NO). "
            "Rows:\n"
            f"{json.dumps(rows, ensure_ascii=False, indent=2)}"
        )
        row_tags = {}
        try:
            resp = llm_fn(prompt)
            data = json.loads(resp)
            if isinstance(data, dict):
                for ident, tags in data.items():
                    if isinstance(tags, list):
                        clean = [t for i, t in enumerate(tags) if isinstance(t, str) and t in allowed_tags and t not in tags[:i]]
                        row_tags[ident] = clean
        except Exception:
            # heuristic per-row if LLM fails
            for row in rows:
                ident = row.get("원료코드_내부") or row.get("CAS_NO") or row.get("id") or row.get("code") or str(_hashable(row))
                row_tags[ident] = _heuristic_tags(field, row, allowed_tags)
        tagged[field] = row_tags

    # heuristic fallback for any missing tags
    for k, v in fields.items():
        if k not in tagged:
            tagged[k] = _heuristic_tags(k, v, allowed_tags)

    return tagged


def _heuristic_tags(field: str, value, allowed_tags: list) -> list:
    name = field.lower()
    tags = []
    if any(t in name for t in ["제품", "batch", "lot", "코드"]):
        tags.append("일반 정보")
    if any(t in name for t in ["영양", "kcal", "kj", "당류", "탄수화물", "나트륨", "단백질", "지방", "brix", "ph"]):
        tags.append("영양·단위")
    if "알레르" in name or "allergen" in name:
        tags.append("알레르겐")
    if any(t in name for t in ["원료", "규격", "배합", "첨가", "ingredient", "additive"]):
        tags.append("첨가물·코드")
    if any(t in name for t in ["유통기한", "표기", "내용량", "기한", "포장"]):
        tags.append("표기·기한")
    if any(t in name for t in ["원산지", "제조지", "공장", "origin"]):
        tags.append("원산지·공장")
    # dedupe and keep allowed only
    return [t for i, t in enumerate(tags) if t in allowed_tags and t not in tags[:i]]


def fld_from_aliases(aliases: list, source: str) -> str:
    for alias in aliases:
        if alias.startswith(f"{source}."):
            return alias.split(".", 1)[1]
    return ""


def _filter_mapping_multiple_sources(mapping: dict) -> dict:
    """Keep only mappings that have entries from 2 or more distinct sources."""
    filtered = {}
    for canonical, aliases in mapping.items():
        sources = set()
        for alias in aliases:
            if "." in alias:
                src, _ = alias.split(".", 1)
                sources.add(src)
        if len(sources) >= 2:
            filtered[canonical] = aliases
    return filtered
