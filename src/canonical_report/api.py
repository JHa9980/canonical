from __future__ import annotations

import os
import json
import uuid
import shutil
from pathlib import Path
from typing import List, Optional
import boto3

from fastapi import FastAPI, Body, UploadFile, File, Form, HTTPException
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

load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI(title="Canonical Report API", version="1.0.0")


@app.get("/health")
def health() -> dict:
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


class ConsistencyRequest(BaseModel):
    per_source_fields: dict = {}
    field_source_provenance: Optional[dict] = None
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
    responses={
        200: {
            "description": "per-source extraction result",
            "content": {"application/json": {"example": extract_example_response}},
        }
    },
)
def api_extract(
    files: List[UploadFile] = File(..., description="Upload PPTX/XLSX/DOCX/PDF/TXT files"),
    schemas_path: str = Form("configs/sections.yaml"),
):
    temp_dir = Path(__file__).resolve().parent.parent.parent / "outputs" / "uploads"
    batch_dir = temp_dir / uuid.uuid4().hex[:8]
    batch_dir.mkdir(parents=True, exist_ok=True)
    saved_paths = []
    for f in files:
        fname = f.filename or "upload"
        dest = batch_dir / fname
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved_paths.append(str(dest))

    try:
        extracted = extract_per_file(
            file_paths=saved_paths,
            schemas_path=schemas_path,
            tagging_llm=gpt_json,
            extraction_llm=gpt_json,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "per_source_fields": extracted["per_source_fields"],
        "field_source_provenance": _field_source_index(extracted["per_source_fields"]),
    }


@app.post(
    "/consistency",
    responses={
        200: {
            "description": "field mapping and consistency diffs",
            "content": {"application/json": {"example": consistency_example_response}},
        }
    },
)
def api_consistency(
    req: ConsistencyRequest = Body(
        ...,
        example={
            "per_source_fields": {
                "lemon_product_base.docx": {"제품명": "레몬탄산음료 베이스"},
                "product_data.xlsx": {"제품명": "Lemon Sparkling Drink"},
            },
            "per_source_provenance": {
                "lemon_product_base.docx": {"제품명": ["lemon_product_base.docx:paragraph_1"]},
                "product_data.xlsx": {"제품명": ["product_data.xlsx:sheet_제품COA_기본정보"]},
            },
            "schemas_path": "configs/sections.yaml",
            "tolerance": {},
            "priority": [],
        },
    ),
):
    schemas = load_section_schemas(req.schemas_path)
    psf = req.per_source_fields or {}
    psp = _resolve_provenance(req)

    mapping_filtered, mapping_full = _compute_mapping(psf, schemas)
    mapped_fields, mapped_prov = apply_field_mapping(psf, psp, mapping_full)
    consistency_main = check_consistency(mapped_fields, tolerance=req.tolerance, priority=req.priority)
    mapping_records = _build_mapping_records(psf, mapping_filtered)
    consistency_mapped = check_consistency(mapping_records, tolerance=req.tolerance, priority=req.priority)
    common_records = _build_common_field_records(psf)
    consistency_common = check_consistency(common_records, tolerance=req.tolerance, priority=req.priority)
    consistency = _merge_consistency(consistency_main, consistency_mapped, consistency_common)
    pref_order_diffs = _order_keys_by_field_order(_all_field_keys(psf), schemas)
    consistency = _sort_diffs(consistency, pref_order_diffs)
    pref_order_mapping = _order_keys_by_field_order(mapping_filtered.keys(), schemas)
    mapping_filtered = _order_dict_by_pref(mapping_filtered, pref_order_mapping)
    return {
        "mapping": mapping_filtered,
        "consistency": consistency.model_dump(),
    }


@app.post(
    "/canonical",
    responses={
        200: {
            "description": "canonical record with tags and PDF path",
            "content": {"application/json": {"example": canonical_example_response}},
        }
    },
)
def api_canonical(
    req: ConsistencyRequest = Body(
        ...,
        example={
            "per_source_fields": {
                "lemon_product_base.docx": {"제품명": "레몬탄산음료 베이스"},
                "product_data.xlsx": {"제품명": "Lemon Sparkling Drink"},
            },
            "per_source_provenance": {
                "lemon_product_base.docx": {"제품명": ["lemon_product_base.docx:paragraph_1"]},
                "product_data.xlsx": {"제품명": ["product_data.xlsx:sheet_제품COA_기본정보"]},
            },
            "schemas_path": "configs/sections.yaml",
            "tolerance": {},
            "priority": [],
        },
    ),
):
    schemas = load_section_schemas(req.schemas_path)
    psf = req.per_source_fields or {}
    psp = _resolve_provenance(req)

    mapping_filtered, mapping_full = _compute_mapping(psf, schemas)
    mapped_fields, mapped_prov = apply_field_mapping(psf, psp, mapping_full)
    consistency_main = check_consistency(mapped_fields, tolerance=req.tolerance, priority=req.priority)
    mapping_records = _build_mapping_records(psf, mapping_filtered)
    consistency_mapped = check_consistency(mapping_records, tolerance=req.tolerance, priority=req.priority)
    common_records = _build_common_field_records(psf)
    consistency_common = check_consistency(common_records, tolerance=req.tolerance, priority=req.priority)
    consistency = _merge_consistency(consistency_main, consistency_mapped, consistency_common)

    merged_records, merged_prov = _merge_records_with_prov(
        psf,
        psp,
        mapped_fields,
        mapped_prov,
        mapping_records,
        common_records,
    )

    canonical = merge_canonical(merged_records, provenance_map=merged_prov, tolerance=req.tolerance, priority=req.priority)
    field_tags = _llm_tag_fields(canonical.fields, gpt_json)
    final_provenance = req.field_source_provenance or _field_source_index(psf)

    # Create a master key order and apply it consistently across all relevant fields
    all_keys = set(canonical.fields.keys()) | set(mapping_filtered.keys()) | set(field_tags.keys()) | set(final_provenance.keys())
    master_order = _preferred_field_order({k: None for k in all_keys}, schemas)

    canonical.fields = _ordered_dict(canonical.fields, master_order)
    consistency = _sort_diffs(consistency, master_order)
    mapping_filtered = _order_dict_by_pref(mapping_filtered, master_order)
    field_tags = _order_dict_by_pref(field_tags, master_order)
    final_provenance = _ordered_dict(final_provenance, master_order)


    pdf_path = None
    pdf_error = None
    s3_uri = None
    try:
        outputs_dir = Path(__file__).resolve().parent.parent.parent / "outputs" / "temp"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        from datetime import datetime

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        pdf_path = outputs_dir / f"report_{stamp}_{uuid.uuid4().hex[:8]}.pdf"
        reporting.render_pdf_report(consistency, canonical, str(pdf_path), field_tags)

        s3_uri, upload_err = _upload_pdf_to_s3(str(pdf_path), stamp)
        if upload_err:
            pdf_error = upload_err
        # remove local copy after upload attempt
        try:
            if pdf_path.exists():
                pdf_path.unlink()
        except Exception:
            pass
    except Exception as e:
        pdf_path = None
        pdf_error = str(e)

    # Payload is now created from the already-sorted canonical object
    canonical_payload = canonical.model_dump()
    canonical_payload.pop("provenance", None)  # remove block-level provenance from canonical payload

    return {
        "mapping": mapping_filtered,
        "consistency": consistency.model_dump(),
        "canonical": canonical_payload,
        "provenance": final_provenance,
        "field_tags": field_tags,
        "pdf_report": s3_uri or (str(pdf_path) if pdf_path else None),
        "pdf_error": pdf_error,
    }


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
    merged = {}
    merged_prov = {src: {k: v[:] for k, v in prov.items()} for src, prov in psp.items()}

    for src, fields in psf.items():
        merged[src] = fields.copy()

    for src, fields in mapped_fields.items():
        merged.setdefault(src, {}).update(fields)
        if src in mapped_prov:
            merged_prov.setdefault(src, {}).update(mapped_prov[src])

    for src, fields in mapping_records.items():
        for k, v in fields.items():
            merged.setdefault(src, {}).setdefault(k, v)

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
            else:
                cur = by_field[d.field]
                if isinstance(cur.values, dict) and isinstance(d.values, dict):
                    merged_vals = cur.values.copy()
                    merged_vals.update({k: v for k, v in d.values.items()})
                    cur.values = merged_vals
                    if cur.suggested_value is None and d.suggested_value is not None:
                        cur.suggested_value = d.suggested_value
                else:
                    cur_sources = len(cur.values) if isinstance(cur.values, dict) else 0
                    new_sources = len(d.values) if isinstance(d.values, dict) else 0
                    if new_sources > cur_sources:
                        by_field[d.field] = d
    merged_diffs = list(by_field.values())
    status = "CONSISTENT" if not merged_diffs else "INCONSISTENT"
    from .models import ConsistencyResult

    return ConsistencyResult(status=status, diffs=merged_diffs)


def _llm_tag_fields(fields: dict, llm_fn) -> dict:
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
    simple_fields = {k: v for k, v in fields.items() if not (isinstance(v, list) and all(isinstance(x, dict) for x in v))}
    row_fields = {k: v for k, v in fields.items() if isinstance(v, list) and all(isinstance(x, dict) for x in v)}

    tagged = {}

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

    for field, rows in row_fields.items():
        prompt = (
            "You are tagging ingredient/spec rows for compliance. "
            f"Allowed tags (only use these): {', '.join(allowed_tags)}. "
            "For each row, return an array of tags from the allowed list. "
            "Respond strictly as JSON object: {identifier: [tags...]}. "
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
            for row in rows:
                ident = (
                    row.get("원료코드_내부")
                    or row.get("CAS_NO")
                    or row.get("id")
                    or row.get("code")
                    or str(row)
                )
                row_tags[ident] = _heuristic_tags(field, row, allowed_tags)
        tagged[field] = row_tags

    for k, v in fields.items():
        if k not in tagged:
            tagged[k] = _heuristic_tags(k, v, allowed_tags)

    return tagged


def _heuristic_tags(field: str, value, allowed_tags: list) -> list:
    name = field.lower()
    tags = []
    if any(t in name for t in ["제품", "batch", "lot", "code"]):
        tags.append("일반 정보")
    if any(t in name for t in ["kcal", "kj", "nutri", "brix", "ph", "sugar", "fat", "carb", "protein", "나트륨", "에너지"]):
        tags.append("영양·단위")
    if "allergen" in name or "알레르" in name:
        tags.append("알레르겐")
    if any(t in name for t in ["ingredient", "additive", "규격", "배합"]):
        tags.append("첨가물·코드")
    if any(t in name for t in ["기한", "표기", "expiry", "shelf", "유통"]):
        tags.append("표기·기한")
    if any(t in name for t in ["원산지", "origin", "공장", "manufacturer"]):
        tags.append("원산지·공장")
    return [t for i, t in enumerate(tags) if t in allowed_tags and t not in tags[:i]]


def _filter_mapping_multiple_sources(mapping: dict) -> dict:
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


def _identity_mapping(per_source_fields: dict) -> dict:
    """
    Build identity mappings for fields that already share the same name across >=2 sources.
    Returns {field: ["src.field", ...]}
    """
    field_sources = {}
    for src, fields in per_source_fields.items():
        for f in fields.keys():
            field_sources.setdefault(f, []).append(src)
    ident = {}
    for f, srcs in field_sources.items():
        if len(srcs) >= 2:
            ident[f] = [f"{src}.{f}" for src in srcs]
    return ident


def _resolve_provenance(req: ConsistencyRequest) -> dict:
    """
    Prefer field_source_provenance (field -> [sources...]) and expand to per_source_provenance.
    Handles sheet-qualified entries like 'file.xlsx:sheet_foo' by keeping the file as source id and full ref as provenance.
    """
    if req.field_source_provenance:
        per_source = {}
        for field, sources in req.field_source_provenance.items():
            for src_entry in sources or []:
                if ":" in src_entry:
                    src, ref = src_entry.split(":", 1)
                    ref_str = f"{src}:{ref}"
                else:
                    src, ref_str = src_entry, src_entry
                per_source.setdefault(src, {}).setdefault(field, []).append(ref_str)
        return per_source
    return {}


def _compute_mapping(psf: dict, schemas: dict):
    mapping_full = map_fields_with_llm(psf, schemas, gpt_json)
    # normalize alias separators (spaces -> dots)
    for k, aliases in list(mapping_full.items()):
        normalized = []
        for alias in aliases:
            normalized.append(alias.replace(" ", "."))
        mapping_full[k] = normalized
    identity_mapping = _identity_mapping(psf)
    if identity_mapping:
        for k, v in identity_mapping.items():
            mapping_full.setdefault(k, []).extend(v)
    # deduplicate aliases
    mapping_full = {k: sorted(set(v)) for k, v in mapping_full.items()}
    mapping_filtered = _filter_mapping_multiple_sources(mapping_full)
    # ensure identity mappings with >=2 sources are always surfaced
    for k, v in identity_mapping.items():
        if len(v) >= 2:
            mapping_filtered.setdefault(k, []).extend(v)
    mapping_filtered = {k: sorted(set(v)) for k, v in mapping_filtered.items()}
    if not mapping_filtered:
        mapping_filtered = mapping_full or {k: v for k, v in identity_mapping.items() if len(v) >= 2}
    return mapping_filtered, mapping_full


def _upload_pdf_to_s3(local_path: str, stamp: str) -> tuple[Optional[str], Optional[str]]:
    """
    Upload a PDF to S3 if bucket/prefix are configured.
    Returns (s3_uri, error_message).
    """
    bucket = os.getenv("S3_BUCKET")
    prefix = os.getenv("S3_PREFIX")
    region = os.getenv("S3_REGION")
    if not bucket or not prefix or not region:
        return None, "S3_BUCKET/S3_PREFIX/S3_REGION not set"
    key = f"{prefix}report_{stamp}_{uuid.uuid4().hex[:8]}.pdf"
    try:
        session = boto3.session.Session(region_name=region)
        s3 = session.client("s3")
        with open(local_path, "rb") as fh:
            s3.upload_fileobj(fh, bucket, key, ExtraArgs={"ContentType": "application/pdf"})
        return f"s3://{bucket}/{key}", None
    except Exception as e:
        return None, str(e)


def _field_source_index(per_source_fields: dict) -> dict:
    """
    Build a field-> [sources...] index using only top-level fields.
    For xlsx-derived fields, include sheet info (use original key) so the sheet is visible in the provenance.
    """
    field_sources = {}
    for src, fields in (per_source_fields or {}).items():
        for field in fields.keys():
            # if xlsx source and original field looked like a sheet, append field name
            if src.lower().endswith(".xlsx"):
                entry = f"{src}:sheet_{field}"
            else:
                entry = src
            field_sources.setdefault(field, set()).add(entry)
    return {k: sorted(v) for k, v in field_sources.items()}


def _ordered_dict(data: dict, order: list[str]) -> dict:
    """
    Return a new dict with keys ordered by `order`, then remaining keys sorted.
    """
    ordered = {}
    seen = set()
    for k in order or []:
        if k in data and k not in seen:
            ordered[k] = data[k]
            seen.add(k)
    for k in sorted(data.keys()):
        if k not in seen:
            ordered[k] = data[k]
    return ordered


def _preferred_field_order(canonical_fields: dict, schemas: dict) -> list[str]:
    """
    Build preferred order for canonical.fields:
    - Follow sections.yaml key order (section keys first, then their field keys).
    - If a key is not present but contains a section name (e.g., 원료규격서목록 vs 원료규격서),
      place that key in the section's slot.
    - Append any remaining canonical keys sorted.
    """
    schema_keys = list(schemas.keys()) if schemas else []
    child_keys = []
    for sec in (schemas or {}).values():
        child_keys.extend(list(sec.get("fields", {}).keys()))
    order_candidates = schema_keys + child_keys
    fields = set(canonical_fields.keys())
    used = set()
    ordered = []
    for sk in order_candidates:
        candidate = None
        if sk in fields:
            candidate = sk
        else:
            matches = [k for k in fields if sk in k]
            if matches:
                candidate = sorted(matches, key=len)[0]
        if candidate and candidate not in used:
            ordered.append(candidate)
            used.add(candidate)
    for k in sorted(fields):
        if k not in used:
            ordered.append(k)
            used.add(k)
    return ordered


def _order_keys_by_field_order(keys: Iterable[str], schemas: dict) -> list[str]:
    """Order keys using the flat field order from schemas, then remaining sorted."""
    from . import reporting

    if schemas:
        section_order = list(schemas.keys())
        field_order = reporting.build_field_order_from_schemas(schemas)
        base_order = section_order + field_order
    else:
        base_order = []
    seen = set()
    ordered = []
    for k in base_order:
        if k in keys and k not in seen:
            ordered.append(k)
            seen.add(k)
    for k in sorted(keys):
        if k not in seen:
            ordered.append(k)
            seen.add(k)
    return ordered


def _order_dict_by_pref(data: dict, pref: list[str]) -> dict:
    """
    Order a dict by preferred keys, then remaining sorted.
    """
    return _ordered_dict(data, pref)


def _all_field_keys(per_source_fields: dict) -> set:
    """Collect all top-level field keys across sources."""
    keys = set()
    for fields in (per_source_fields or {}).values():
        keys.update(fields.keys())
    return keys


def _sort_diffs(consistency_obj, preferred_order: list[str]):
    if not preferred_order or not getattr(consistency_obj, "diffs", None):
        return consistency_obj
    order_map = {f: i for i, f in enumerate(preferred_order)}
    consistency_obj.diffs = sorted(
        consistency_obj.diffs,
        key=lambda d: (order_map.get(d.field, len(order_map)), d.field),
    )
    return consistency_obj
