"""Reporting utilities: build human-readable summaries and output artifacts."""

from __future__ import annotations

import json
from typing import List
from collections import defaultdict

from .models import CanonicalRecord, ConsistencyResult


def build_llm_report_prompt(consistency: ConsistencyResult, canonical: CanonicalRecord) -> str:
    return (
        "Write a concise QA report summarizing inconsistencies and the chosen canonical values.\n"
        "Focus on actionable differences and reference source_ids when available.\n"
        "Data follows:\n"
        f"Consistency: {consistency.model_dump_json(indent=2)}\n"
        f"Canonical: {canonical.model_dump_json(indent=2)}"
    )


def render_text_report(consistency: ConsistencyResult, canonical: CanonicalRecord) -> str:
    lines: List[str] = []
    lines.append(f"Consistency status: {consistency.status}")
    if consistency.diffs:
        lines.append("Inconsistencies:")
        for diff in consistency.diffs:
            lines.append(f"- {diff.field}: {json.dumps(diff.values)} -> suggested {diff.suggested_value} ({diff.rationale})")
    else:
        lines.append("All fields consistent.")
    lines.append("\nCanonical record:")
    for key, value in canonical.fields.items():
        if value is None:
            continue
        prov = ", ".join(canonical.provenance.get(key, []))
        lines.append(f"- {key}: {value} [from: {prov}]")
    return "\n".join(lines)


def tag_canonical_fields(canonical: CanonicalRecord) -> list:
    """
    Build a tagged view of canonical fields for UI cards.
    Tags are inferred via simple rules on field names; adjust as needed.
    """
    tag_map = {
        "일반 정보": {"제품명", "제품코드", "내부제품코드", "브랜드명", "제조국가", "제조일자", "유통기한"},
        "영양·단위": {
            "에너지_kcal",
            "에너지_kJ",
            "탄수화물_g",
            "당류_g",
            "단백질_g",
            "지방_g",
            "포화지방_g",
            "식염_g",
            "나트륨_mg",
            "Brix",
            "pH",
        },
        "알레르겐": {"알레르기", "알레르기정보"},
        "첨가물·코드": {"원료규격_테이블", "배합표", "원료규격서목록"},
        "포기·기한": {"내용량", "내용량표기형식", "유통기한"},
        "원산지·공장": {"원산지", "제조원", "제조지"},
    }

    def tags_for_field(name: str) -> List[str]:
        found = []
        for tag, names in tag_map.items():
            if name in names or any(name.startswith(n) for n in names):
                found.append(tag)
        if not found:
            found.append("기타")
        return found

    tagged = []
    for field, value in canonical.fields.items():
        if value is None:
            continue
        tagged.append(
            {
                "field": field,
                "value": value,
                "tags": tags_for_field(field),
            }
        )
    return tagged
