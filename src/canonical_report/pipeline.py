"""Pipeline orchestrator for canonical report generation."""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import consistency, ingestion, reporting, structuring
from .models import CanonicalRecord, ConsistencyResult, RawBlock, SectionPayload, TaggedBlock

LLMFn = Callable[[str], str]


def _block_text(block: RawBlock) -> str:
    if block.block_type == "text":
        return block.text or ""
    if block.block_type == "table":
        rows = block.rows or []
        return "\n".join(["\t".join([str(cell or "") for cell in row]) for row in rows])
    return ""


def _prune_values_not_in_source(payload: SectionPayload, blocks: Dict[str, RawBlock]) -> SectionPayload:
    """If a scalar value is not present in the contributing blocks' text, drop it to reduce hallucinations."""
    valid_blocks = []
    for bid in payload.provenance or []:
        # provenance may carry "block @ source" format; split and take block id part
        pure_bid = bid.split("@")[0].strip()
        if pure_bid in blocks:
            valid_blocks.append(blocks[pure_bid])
    content = "\n".join([_block_text(b) for b in valid_blocks])
    new_data = {}
    for k, v in payload.data.items():
        if v is None:
            new_data[k] = v
            continue
        # only check simple scalars
        if isinstance(v, (str, int, float)):
            if str(v) in content:
                new_data[k] = v
            else:
                new_data[k] = None
        else:
            new_data[k] = v
    payload.data = new_data
    return payload


def _derive_from_tables(per_source: Dict[str, Dict[str, object]]) -> Dict[str, object]:
    """Derive missing ingredient_list and product_name_ko from available tables/names."""
    derived: Dict[str, object] = {}
    # derive ingredient_list from ingredients_table or specs_table
    names: set[str] = set()
    for rec in per_source.values():
        tbl = rec.get("배합표") or rec.get("원료규격_테이블") or rec.get("ingredients_table") or rec.get("specs_table")
        if isinstance(tbl, list):
            for row in tbl:
                if isinstance(row, dict):
                    for key in ["원료명_국문", "원료명", "원료규격서목록", "원료표준명_영문", "원료명_영문"]:
                        if key in row and row[key]:
                            names.add(str(row[key]))
                    if isinstance(row.get("규격"), dict):
                        for key in ["원료규격서목록", "원료명", "원료표준명_영문"]:
                            if key in row["규격"] and row["규격"][key]:
                                names.add(str(row["규격"][key]))
    if names:
        derived["원재료명_목록"] = list(names)

    # derive product_name_ko from any source value containing Hangul
    for rec in per_source.values():
        name_ko = rec.get("제품명_국문") or rec.get("product_name_ko")
        if isinstance(name_ko, str) and any("\uac00" <= ch <= "\ud7a3" for ch in name_ko):
            derived["제품명_국문"] = name_ko
            break
        name_en = rec.get("제품명_영문") or rec.get("product_name_en")
        if isinstance(name_en, str) and any("\uac00" <= ch <= "\ud7a3" for ch in name_en):
            derived["제품명_국문"] = name_en
            break
    return derived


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
    # 1) Ingestion
    raw_blocks = ingestion.ingest_documents(file_paths)
    block_map = {b.block_id: b for b in raw_blocks}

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
    per_source: Dict[str, Dict[str, object]] = {}
    per_source_prov: Dict[str, Dict[str, List[str]]] = {}
    for payload in payloads:
        source = payload.source_id or "unknown"
        per_source.setdefault(source, {}).update(payload.data)
        prov_map = per_source_prov.setdefault(source, {})
        for field in payload.data.keys():
            prov_map.setdefault(field, []).extend(
                [f"{source}:{bid}" for bid in (payload.provenance or [])]
            )

    # Derive missing key fields (e.g., ingredient_list, product_name_ko)
    derived = _derive_from_tables(per_source)
    if derived:
        per_source.setdefault("derived", {}).update(derived)
        per_source_prov.setdefault("derived", {}).update({k: ["derived"] for k in derived.keys()})

    # 4) Consistency
    consistency_result: ConsistencyResult = consistency.compare_records(
        per_source, tolerance=tolerance, priority=priority_order
    )
    canonical: CanonicalRecord = consistency.canonicalize(
        per_source,
        schema_version="v1",
        priority=None,
        tolerance=tolerance,
        provenance_map=per_source_prov,
    )

    # 5) Reporting
    text_report = reporting.render_text_report(consistency_result, canonical)

    return {
        "raw_blocks": raw_blocks,
        "tagged_blocks": tagged_blocks,
        "section_payloads": payloads,
        "consistency": consistency_result,
        "canonical": canonical,
        "report_text": text_report,
        "report_prompt": reporting.build_llm_report_prompt(consistency_result, canonical),
    }
