"""Pipeline orchestrator for canonical report generation."""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Set, Tuple
import re
import json
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import consistency, ingestion, reporting, structuring
from .models import CanonicalRecord, ConsistencyResult, RawBlock, SectionPayload, TaggedBlock

LLMFn = Callable[[str], str]


def _is_effective_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, list):
        if not value:
            return False
        return any(_is_effective_value(v) for v in value)
    if isinstance(value, dict):
        if not value:
            return False
        return any(_is_effective_value(v) for v in value.values())
    return True


def _extract_json_blocks(raw_blocks: List[RawBlock]):
    """
    If text contains JSON, merge it into per-source fields (prefer full-page text when available).
    """
    per_source: Dict[str, Dict[str, object]] = {}
    prov: Dict[str, Dict[str, List[str]]] = {}
    consumed: Set[str] = set()
    text_by_source: Dict[str, List[Tuple[str, str, bool]]] = {}

    def _load_json_fragment(txt: str):
        # naïve slice from first { to last }, then fallback to json loads directly
        first = txt.find("{")
        last = txt.rfind("}")
        if first != -1 and last != -1 and last > first:
            frag = txt[first : last + 1]
            frag = re.sub(r",\\s*([}\\]])", r"\\1", frag)
            try:
                return json.loads(frag)
            except Exception:
                pass
        try:
            return json.loads(txt)
        except Exception:
            return None

    # aggregate by source first to capture multi-block/page JSON
    for b in raw_blocks:
        if b.block_type != "text":
            continue
        # skip aggregated docx full-text so LLM can produce paragraph-level provenance
        if b.file_type == "docx" and "document_full_text" in b.block_id:
            continue
        text = (b.text or "").strip()
        if not text:
            continue
        is_full = "full_text" in b.block_id
        text_by_source.setdefault(b.source_id, []).append((b.block_id, text, is_full))

    for src, items in text_by_source.items():
        full_items = [it for it in items if it[2]]
        selected = full_items if full_items else items
        combined = "\n".join(t for _, t, _ in selected)
        obj = _load_json_fragment(combined)
        if obj is None:
            continue
        per_source.setdefault(src, {})
        prov.setdefault(src, {})
        consumed.update(bid for bid, _, _ in selected)
        ref = f"{src}:{selected[0][0]}"
        if isinstance(obj, dict):
            for k, v in obj.items():
                per_source[src][k] = v
                prov[src].setdefault(k, []).append(ref)
        else:
            per_source[src]["value"] = obj
            prov[src].setdefault("value", []).append(ref)

    # fallback: per-block extraction for sources not yet parsed
    for b in raw_blocks:
        if b.block_type != "text":
            continue
        # skip docx aggregated block to preserve paragraph-level provenance via LLM
        if b.file_type == "docx" and "document_full_text" in b.block_id:
            continue
        if b.source_id in per_source:
            continue
        text = (b.text or "").strip()
        if not text:
            continue
        obj = _load_json_fragment(text)
        if obj is None:
            continue
        consumed.add(b.block_id)
        src = b.source_id
        per_source.setdefault(src, {})
        prov.setdefault(src, {})
        ref = f"{src}:{b.block_id}"
        if isinstance(obj, dict):
            for k, v in obj.items():
                per_source[src][k] = v
                prov[src].setdefault(k, []).append(ref)
        else:
            per_source[src]["value"] = obj
            prov[src].setdefault("value", []).append(ref)
    return per_source, prov, consumed


def _merge_xlsx_tables(raw_blocks: List[RawBlock], per_source: Dict[str, Dict[str, object]], prov: Dict[str, Dict[str, List[str]]]):
    """
    Add raw table blocks into per_source as-is to ensure structured data is available without LLM.
    For 2-column tables (name/value), convert to dict; else keep rows.
    Key: block_id (e.g., sheet_<sheetname>)
    """
    for b in raw_blocks:
        if b.block_type != "table":
            continue
        if b.file_type not in ("xlsx", "docx", "pptx", "pdf"):
            continue
        src = b.source_id
        per_source.setdefault(src, {})
        prov.setdefault(src, {})
        # use sheet name without the "sheet_" prefix as the field key
        clean_key = b.block_id[6:] if b.block_id.startswith("sheet_") else b.block_id

        # try to map 2-column sheets to dict
        rows = b.rows or []
        dict_mode = False
        if rows and all(len(r) == 2 for r in rows):
            try:
                mapped = {}
                header_keywords = {"항목", "item", "field", "구분", "key"}
                value_keywords = {"값", "value", "내용", "val"}
                
                for idx, r in enumerate(rows):
                    key = r[0]
                    val = r[1] if len(r) > 1 else None
                    if key in (None, ""):
                        raise ValueError
                    
                    # Heuristic: Skip header row if it looks like metadata
                    # Only check the first row
                    if idx == 0:
                        s_key = str(key).strip().lower()
                        s_val = str(val).strip().lower() if val else ""
                        if s_key in header_keywords and (not s_val or s_val in value_keywords):
                            continue

                    mapped[str(key)] = val
                per_source[src].setdefault(clean_key, mapped)
                dict_mode = True
            except Exception:
                dict_mode = False
        # if not dict mode, try header+rows -> list of dicts
        if not dict_mode and rows:
            header = rows[0]
            body = rows[1:]
            if len(header) > 1:
                records = []
                for r in body:
                    rec = {}
                    for col_idx, col_name in enumerate(header):
                        if col_name in (None, ""):
                            continue
                        rec[str(col_name)] = r[col_idx] if col_idx < len(r) else None
                    if rec:
                        records.append(rec)
                if records:
                    per_source[src].setdefault(clean_key, records)
                    dict_mode = True
        if not dict_mode:
            per_source[src].setdefault(clean_key, rows)
        prov[src].setdefault(clean_key, []).append(f"{src}:{b.block_id}")


def _run_llm_parallel(prompts: List[str], llm_fn: LLMFn, max_workers: int = 8) -> List[str]:
    """Run LLM calls in parallel to reduce total latency."""
    results = [None] * len(prompts)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_idx = {executor.submit(llm_fn, prompt): idx for idx, prompt in enumerate(prompts)}
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            results[idx] = future.result()
    return results


def _extract_key_value_lines(
    raw_blocks: List[RawBlock],
    skip_block_ids: Set[str] | None = None,
    skip_sources: Set[str] | None = None,
):
    """
    Extract simple key/value pairs from text blocks (e.g., 'Name: Value', 'Key\tValue').
    """
    per_source: Dict[str, Dict[str, object]] = {}
    prov: Dict[str, Dict[str, List[str]]] = {}
    patterns = [
        re.compile(r"^\s*([^:\-\t]{1,80}?)\s*[:\-\u2013]\s*(.+)$"),
        re.compile(r"^\s*([^\t]{1,80}?)\t+(.+)$"),
    ]
    for b in raw_blocks:
        if b.block_type != "text":
            continue
        if skip_block_ids and b.block_id in skip_block_ids:
            continue
        if skip_sources and b.source_id in skip_sources:
            continue
        src = b.source_id
        for line in (b.text or "").splitlines():
            text = line.strip()
            if not text:
                continue
            if text.startswith(("{", "[", "}", "]")):
                continue
            if re.match(r'^\s*"[^\"]+"\s*[:\[]', text):
                continue
            matched = None
            for pat in patterns:
                m = pat.match(text)
                if m:
                    matched = m
                    break
            if not matched:
                continue
            key = matched.group(1).strip()
            value = matched.group(2).strip()
            if not key or not value:
                continue
            per_source.setdefault(src, {})
            prov.setdefault(src, {})
            if not _is_effective_value(per_source[src].get(key)):
                per_source[src][key] = value
            prov[src].setdefault(key, []).append(f"{src}:{b.block_id}")
    return per_source, prov


def _merge_field_maps(
    base_fields: Dict[str, Dict[str, object]],
    base_prov: Dict[str, Dict[str, List[str]]],
    extra_fields: Dict[str, Dict[str, object]],
    extra_prov: Dict[str, Dict[str, List[str]]],
):
    """
    Merge extra_fields into base_fields without overriding effective existing values.
    """
    for src, fields in extra_fields.items():
        rec = base_fields.setdefault(src, {})
        prov = base_prov.setdefault(src, {})
        for key, val in fields.items():
            if not _is_effective_value(val):
                continue
            if not _is_effective_value(rec.get(key)):
                rec[key] = val
            prov.setdefault(key, []).extend(extra_prov.get(src, {}).get(key, []) or [])


def _dedup_provenance(per_source_prov: Dict[str, Dict[str, List[str]]]):
    for src, provs in per_source_prov.items():
        for k, lst in provs.items():
            seen = set()
            deduped = []
            for item in lst:
                if item in seen:
                    continue
                seen.add(item)
                deduped.append(item)
            provs[k] = deduped


def _coarse_provenance(per_source_fields: Dict[str, Dict[str, object]]) -> Dict[str, Dict[str, List[str]]]:
    """
    Simplified provenance: only track which source file each field came from (no block-level granularity).
    """
    coarse: Dict[str, Dict[str, List[str]]] = {}
    for src, fields in per_source_fields.items():
        for field in fields.keys():
            coarse.setdefault(src, {})[field] = [src]
    return coarse


def _propagate_nested_provenance(
    per_source_fields: Dict[str, Dict[str, object]],
    per_source_prov: Dict[str, Dict[str, List[str]]],
):
    """
    For nested dict fields, propagate parent provenance to child keys if child provenance is missing.
    Avoids missing provenance when JSON is nested (e.g., 제품기본정보.제품명).
    Skips list-of-dict to prevent key collisions.
    """
    for src, fields in per_source_fields.items():
        provs = per_source_prov.setdefault(src, {})
        for key, val in fields.items():
            refs = provs.get(key)
            if not refs:
                continue
            if isinstance(val, dict):
                for child_key in val.keys():
                    provs.setdefault(child_key, []).extend(refs)
            # skip list-of-dict to avoid duplicated keys per row


def run_pipeline(
    file_paths: Iterable[str],
    schemas_path: str,
    tagging_llm: LLMFn,
    extraction_llm: LLMFn,
    mapping_llm: LLMFn | None = None,
    tolerance: Dict[str, float] | None = None,
    priority_order: Iterable[str] | None = None,
):
    extracted = extract_per_file(
        file_paths=file_paths,
        schemas_path=schemas_path,
        tagging_llm=tagging_llm,
        extraction_llm=extraction_llm,
    )

    # Optional field mapping via LLM (cross-source, semantic)
    mapping_llm = mapping_llm or tagging_llm
    schemas = structuring.load_section_schemas(schemas_path)
    mapping = map_fields_with_llm(extracted["per_source_fields"], schemas, mapping_llm)
    mapped_fields, mapped_prov = apply_field_mapping(
        extracted["per_source_fields"], extracted["per_source_provenance"], mapping
    )

    consistency_result: ConsistencyResult = check_consistency(
        mapped_fields, tolerance=tolerance, priority=priority_order
    )
    canonical: CanonicalRecord = merge_canonical(
        mapped_fields,
        provenance_map=mapped_prov,
        tolerance=tolerance,
        priority=priority_order,
    )

    field_order = reporting.build_field_order_from_schemas(schemas)
    text_report = reporting.render_text_report(consistency_result, canonical, field_order=field_order)

    return {
        "raw_blocks": extracted["raw_blocks"],
        "tagged_blocks": extracted["tagged_blocks"],
        "section_payloads": extracted["section_payloads"],
        "consistency": consistency_result,
        "canonical": canonical,
        "report_text": text_report,
        "report_prompt": reporting.build_llm_report_prompt(consistency_result, canonical),
    }


def extract_per_file(
    file_paths: Iterable[str],
    schemas_path: str,
    tagging_llm: LLMFn,
    extraction_llm: LLMFn,
):
    """Ingest -> tag -> extract; return per-source fields/provenance without consistency/canonical merge."""
    # 1) Ingestion
    raw_blocks = ingestion.ingest_documents(file_paths)
    json_fields, json_prov, json_consumed = _extract_json_blocks(raw_blocks)
    _merge_xlsx_tables(raw_blocks, json_fields, json_prov)
    json_sources = set(json_fields.keys())
    kv_fields, kv_prov = _extract_key_value_lines(
        raw_blocks, skip_block_ids=json_consumed, skip_sources=json_sources
    )
    _merge_field_maps(json_fields, json_prov, kv_fields, kv_prov)
    _propagate_nested_provenance(json_fields, json_prov)
    _dedup_provenance(json_prov)

    # exclude structured xlsx tables and JSON-consumed/source blocks from LLM tagging/extraction
    llm_blocks = [
        b
        for b in raw_blocks
        if not (b.file_type == "xlsx" and b.block_type == "table")
        and b.block_id not in json_consumed
        and b.source_id not in json_sources
    ]
    block_map = {b.block_id: b for b in llm_blocks}

    # 2) Tagging
    schemas = structuring.load_section_schemas(schemas_path)
    labels = schemas.keys()
    tag_prompts = structuring.build_tagging_prompts(llm_blocks, labels)
    tag_responses = _run_llm_parallel([p.prompt for p in tag_prompts], tagging_llm)
    tagged_blocks: List[TaggedBlock] = [
        structuring.parse_tagging_response(resp) for resp in tag_responses
    ]

    # 3) Extraction
    extraction_prompts = structuring.build_extraction_prompts(tagged_blocks, block_map, schemas)
    extraction_responses = _run_llm_parallel([p.prompt for p in extraction_prompts], extraction_llm)
    payloads: List[SectionPayload] = []
    for prompt, response in zip(extraction_prompts, extraction_responses):
        payload = structuring.assemble_section_payloads([response])[0]
        # enforce source_id to match the blocks' source file
        block_id = prompt.block_ids[0]
        payload.source_id = block_map[block_id].source_id
        # ensure provenance has the contributing block
        if not payload.provenance:
            payload.provenance = list(prompt.block_ids)
        payloads.append(payload)

    # Organize per source for consistency
    per_source: Dict[str, Dict[str, object]] = {k: v.copy() for k, v in json_fields.items()}
    per_source_prov: Dict[str, Dict[str, List[str]]] = {
        k: {fk: fv[:] for fk, fv in prov.items()} for k, prov in json_prov.items()
    }
    for payload in payloads:
        source = payload.source_id or "unknown"
        rec = per_source.setdefault(source, {})
        prov_map = per_source_prov.setdefault(source, {})
        for field, value in payload.data.items():
            if field == "value":
                continue  # 불필요 필드 건너뜀
            # prune list rows with no identifiers
            if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
                filtered = []
                for row in value:
                    identifiers = [
                        row.get("원료명_국문"),
                        row.get("원료명_영문"),
                        row.get("원료코드_내부"),
                        row.get("CAS_NO"),
                        row.get("원료표준명_영문"),
                    ]
                    if any(idv not in (None, "") for idv in identifiers):
                        filtered.append(row)
                if not filtered:
                    continue
                value = filtered
            existing = rec.get(field)
            if _is_effective_value(value):
                if not _is_effective_value(existing):
                    rec[field] = value
                prov_map.setdefault(field, []).extend(
                    [f"{source}:{bid}" for bid in (payload.provenance or [])]
                )
            else:
                # 비효율 값은 무시 (이미 값이 없을 때만 참고)
                if field not in rec and _is_effective_value(value):
                    rec[field] = value

    _propagate_nested_provenance(per_source, per_source_prov)
    _dedup_provenance(per_source_prov)

    return {
        "raw_blocks": raw_blocks,
        "tagged_blocks": tagged_blocks,
        "section_payloads": payloads,
        "per_source_fields": per_source,
        "per_source_provenance": per_source_prov,
        "schemas": schemas,
    }


def check_consistency(
    per_source_fields: Dict[str, Dict[str, object]],
    tolerance: Dict[str, float] | None = None,
    priority: Iterable[str] | None = None,
) -> ConsistencyResult:
    return consistency.compare_records(per_source_fields, tolerance=tolerance, priority=priority)


def merge_canonical(
    per_source_fields: Dict[str, Dict[str, object]],
    provenance_map: Dict[str, Dict[str, List[str]]] | None = None,
    tolerance: Dict[str, float] | None = None,
    priority: Iterable[str] | None = None,
) -> CanonicalRecord:
    return consistency.canonicalize(
        per_source_fields,
        schema_version="v1",
        priority=priority,
        tolerance=tolerance,
        provenance_map=provenance_map,
    )


def map_fields_with_llm(
    per_source_fields: Dict[str, Dict[str, object]],
    schemas: Dict[str, Dict],
    llm_fn: LLMFn,
) -> Dict[str, List[str]]:
    """
    Ask LLM to group semantically equivalent fields across sources into canonical keys.
    Returns mapping: {canonical_field: ["source.field", ...], ...}
    """
    # Collect available fields per source (top-level only for simplicity)
    source_summaries = []
    for src, fields in per_source_fields.items():
        source_summaries.append({"source": src, "fields": list(fields.keys())})
    canonical_fields = []
    for section in schemas.values():
        canonical_fields.extend(section.get("fields", {}).keys())

    prompt = (
        "You are aligning product label data for international can-label compliance. "
        "Given source fields from multiple documents, group fields that represent the same concept. "
        "Return JSON mapping {canonical_field: [\"source.field\", ...]} using only the provided canonical_field list. "
        "Use Korean canonical field names when provided. Do not invent new canonical fields.\n\n"
        f"Canonical fields:\n{json.dumps(canonical_fields, ensure_ascii=False)}\n"
        f"Sources and fields:\n{json.dumps(source_summaries, ensure_ascii=False)}"
    )
    try:
        resp = llm_fn(prompt)
        mapping = json.loads(resp)
        if isinstance(mapping, dict):
            return mapping
    except Exception:
        pass
    return {}


def apply_field_mapping(
    per_source_fields: Dict[str, Dict[str, object]],
    per_source_prov: Dict[str, Dict[str, List[str]]],
    mapping: Dict[str, List[str]],
) -> tuple[Dict[str, Dict[str, object]], Dict[str, Dict[str, List[str]]]]:
    """
    Apply LLM-produced mapping to merge differently named fields under canonical field keys.
    mapping format: {canonical_field: ["source.field", ...]}
    Only top-level fields are considered.
    """
    mapped_fields: Dict[str, Dict[str, object]] = {}
    mapped_prov: Dict[str, Dict[str, List[str]]] = {}
    for src, fields in per_source_fields.items():
        for canonical, aliases in mapping.items():
            for alias in aliases:
                if "." not in alias:
                    continue
                alias_src, alias_field = alias.split(".", 1)
                if alias_src != src:
                    continue
                if alias_field not in fields:
                    continue
                val = fields[alias_field]
                mapped_fields.setdefault(src, {})[canonical] = val
                if alias_field in per_source_prov.get(src, {}):
                    mapped_prov.setdefault(src, {}).setdefault(canonical, []).extend(
                        per_source_prov[src][alias_field]
                    )
    # also keep untouched fields that match canonical names directly
    canonical_set = set(mapping.keys())
    for src, fields in per_source_fields.items():
        for field, val in fields.items():
            if field in canonical_set:
                mapped_fields.setdefault(src, {})[field] = val
                if field in per_source_prov.get(src, {}):
                    mapped_prov.setdefault(src, {}).setdefault(field, []).extend(
                        per_source_prov[src][field]
                    )
    return mapped_fields, mapped_prov
