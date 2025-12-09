"""Pipeline orchestrator for canonical report generation."""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List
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


def _prune_language_mismatch(per_source: Dict[str, Dict[str, object]]) -> Dict[str, Dict[str, object]]:
    """
    Remove values that don't match the language hint in field names:
    - *_국문 : must contain Hangul; otherwise set to None/remove.
    - *_영문 : if contains Hangul only, set to None/remove.
    Applies to top-level strings and strings inside list-of-dict rows.
    """
    def has_hangul(s: str) -> bool:
        return any("가" <= ch <= "힣" for ch in s)

    cleaned: Dict[str, Dict[str, object]] = {}
    for src, fields in per_source.items():
        new_fields: Dict[str, object] = {}
        for key, val in fields.items():
            # handle scalars
            if isinstance(val, str):
                if key.endswith("_국문") and not has_hangul(val):
                    continue
                if key.endswith("_영문") and has_hangul(val):
                    continue
                new_fields[key] = val
                continue
            # handle list of dict rows
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                rows = []
                for row in val:
                    if not isinstance(row, dict):
                        continue
                    new_row = {}
                    for rk, rv in row.items():
                        if isinstance(rv, str):
                            if rk.endswith("_국문") and not has_hangul(rv):
                                continue
                            if rk.endswith("_영문") and has_hangul(rv):
                                continue
                        new_row[rk] = rv
                    rows.append(new_row)
                if rows:
                    new_fields[key] = rows
                continue
            new_fields[key] = val
        cleaned[src] = new_fields
    return cleaned


def _extract_json_blocks(raw_blocks: List[RawBlock]):
    """
    If a text block contains JSON (starts with or contains '{' or '[' and loads), merge it into per-source fields.
    This is a deterministic helper to avoid relying on LLM for plain JSON content.
    """
    per_source: Dict[str, Dict[str, object]] = {}
    prov: Dict[str, Dict[str, List[str]]] = {}
    for b in raw_blocks:
        if b.block_type != "text":
            continue
        text = (b.text or "").strip()
        if not text:
            continue
        # find first JSON-looking char
        start_idx = None
        for ch in ("{", "["):
            idx = text.find(ch)
            if idx != -1:
                start_idx = idx if start_idx is None else min(start_idx, idx)
        if start_idx is None:
            continue
        candidate = text[start_idx:]
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        src = b.source_id
        per_source.setdefault(src, {})
        prov.setdefault(src, {})
        if isinstance(obj, dict):
            for k, v in obj.items():
                per_source[src][k] = v
                prov[src].setdefault(k, []).append(f"{src}:{b.block_id}")
        else:
            # top-level list -> store under a generic key
            per_source[src]["value"] = obj
            prov[src].setdefault("value", []).append(f"{src}:{b.block_id}")
    return per_source, prov


def _run_llm_parallel(prompts: List[str], llm_fn: LLMFn, max_workers: int = 8) -> List[str]:
    """Run LLM calls in parallel to reduce total latency."""
    results = [None] * len(prompts)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_idx = {executor.submit(llm_fn, prompt): idx for idx, prompt in enumerate(prompts)}
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            results[idx] = future.result()
    return results


def run_pipeline(
    file_paths: Iterable[str],
    schemas_path: str,
    tagging_llm: LLMFn,
    extraction_llm: LLMFn,
    tolerance: Dict[str, float] | None = None,
    priority_order: Iterable[str] | None = None,
):
    extracted = extract_per_file(
        file_paths=file_paths,
        schemas_path=schemas_path,
        tagging_llm=tagging_llm,
        extraction_llm=extraction_llm,
    )

    consistency_result: ConsistencyResult = check_consistency(
        extracted["per_source_fields"], tolerance=tolerance, priority=priority_order
    )
    canonical: CanonicalRecord = merge_canonical(
        extracted["per_source_fields"],
        provenance_map=extracted["per_source_provenance"],
        tolerance=tolerance,
        priority=priority_order,
    )

    text_report = reporting.render_text_report(consistency_result, canonical)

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
    block_map = {b.block_id: b for b in raw_blocks}
    json_fields, json_prov = _extract_json_blocks(raw_blocks)

    # 2) Tagging
    schemas = structuring.load_section_schemas(schemas_path)
    labels = schemas.keys()
    tag_prompts = structuring.build_tagging_prompts(raw_blocks, labels)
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

    # prune values that don't match language hints in field names
    per_source = _prune_language_mismatch(per_source)

    return {
        "raw_blocks": raw_blocks,
        "tagged_blocks": tagged_blocks,
        "section_payloads": payloads,
        "per_source_fields": per_source,
        "per_source_provenance": per_source_prov,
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
