from __future__ import annotations

import os
from typing import List, Optional

from fastapi import FastAPI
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

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI(title="Canonical Report API", version="1.0.0")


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


@app.post("/extract")
def api_extract(req: ExtractRequest):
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


@app.post("/consistency")
def api_consistency(req: ConsistencyRequest):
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


@app.post("/canonical")
def api_canonical(req: ConsistencyRequest):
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
    return {
        "mapping": mapping_filtered,
        "consistency": consistency.model_dump(),
        "canonical": canonical.model_dump(),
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
