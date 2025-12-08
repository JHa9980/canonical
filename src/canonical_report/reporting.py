"""Reporting utilities: build human-readable summaries and output artifacts."""

from __future__ import annotations

import json
from typing import List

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
