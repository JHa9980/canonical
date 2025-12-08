"""LLM-assisted structuring utilities: tagging and section extraction prompts."""

from __future__ import annotations

import json
from typing import Dict, Iterable, List, Sequence

import yaml

from .models import ExtractionPrompt, RawBlock, SectionPayload, TaggingPrompt, TaggedBlock


def load_section_schemas(config_path: str) -> Dict[str, Dict]:
    with open(config_path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _block_to_text(block: RawBlock) -> str:
    if block.block_type == "text":
        return block.text or ""
    if block.block_type == "table":
        rows = block.rows or []
        return "\n".join(["\t".join([str(cell or "") for cell in row]) for row in rows])
    return ""


def build_tagging_prompts(blocks: Sequence[RawBlock], labels: Iterable[str]) -> List[TaggingPrompt]:
    label_text = ", ".join(labels)
    prompts: List[TaggingPrompt] = []
    for block in blocks:
        content = _block_to_text(block)
        prompt = (
            "Classify the following block into zero or more of the listed labels. "
            "Do not rewrite content. Return JSON {block_id, tags:[...], confidence}.\n"
            f"Labels: {label_text}\n"
            f"Block ({block.block_id}):\n{content}"
        )
        prompts.append(TaggingPrompt(block_id=block.block_id, prompt=prompt))
    return prompts


def parse_tagging_response(response_text: str) -> TaggedBlock:
    data = json.loads(response_text)
    return TaggedBlock(**data)


def build_extraction_prompts(
    tagged_blocks: Sequence[TaggedBlock],
    blocks: Dict[str, RawBlock],
    schemas: Dict[str, Dict],
) -> List[ExtractionPrompt]:
    # 섹션-소스별로 관련 블록을 묶어 한번에 추출 (파일 단위 provenance 보존)
    section_source_to_blocks: Dict[tuple, List[str]] = {}
    for tagged in tagged_blocks:
        for section in tagged.tags:
            if section not in schemas:
                continue
            bid = str(tagged.block_id)
            if bid not in blocks:
                continue
            src = blocks[bid].source_id
            section_source_to_blocks.setdefault((section, src), []).append(bid)

    prompts: List[ExtractionPrompt] = []
    for (section, source_id), block_ids in section_source_to_blocks.items():
        schema_fields = schemas[section].get("fields", {})
        schema_version = schemas[section].get("schema_version", "v1")
        field_hints = schemas[section].get("field_hints", {})

        valid_block_ids = [bid for bid in block_ids if bid in blocks]
        if not valid_block_ids:
            continue

        contents = []
        for bid in valid_block_ids:
            block = blocks[bid]
            contents.append(f"[{bid} @ {block.source_id}] {_block_to_text(block)}")
        content_str = "\n\n".join(contents)

        prompt = (
            f"Extract ONLY the fields of section '{section}' using schema version {schema_version}.\n"
            f"Schema fields (JSON keys expected): {json.dumps(list(schema_fields.keys()))}\n"
            f"Field hints (may include Korean labels/units): {json.dumps(field_hints, ensure_ascii=False)}\n"
            "Rules:\n"
            "- Do not invent values. Use null if missing.\n"
            "- Preserve source language (예: 한국어) as-is; do not translate.\n"
            "- If multiple languages appear, prefer Korean text; otherwise use the most faithful source value.\n"
            "- Prefer values explicitly present in the content; avoid null when value is present.\n"
            "- Stay within the provided block content only.\n"
            "- Return JSON {section, schema_version, data, source_id, provenance, extraction_notes}.\n"
            f"- Use source_id='{source_id}'. Include provenance listing the block_ids used.\n"
            "Content blocks:\n"
            f"{content_str}"
        )
        prompts.append(
            ExtractionPrompt(section=section, block_ids=valid_block_ids, prompt=prompt)
        )
    return prompts


def assemble_section_payloads(responses: Sequence[str]) -> List[SectionPayload]:
    payloads: List[SectionPayload] = []
    for resp in responses:
        data = json.loads(resp)
        # Normalize provenance to list
        prov = data.get("provenance")
        if prov is None:
            data["provenance"] = []
        elif isinstance(prov, str):
            data["provenance"] = [prov]
        elif not isinstance(prov, list):
            data["provenance"] = [str(prov)]
        # Coerce data payload into dict if LLM returned a list (e.g., table rows)
        if isinstance(data.get("data"), list):
            data["data"] = {"value": data["data"]}
        payloads.append(SectionPayload(**data))
    return payloads
