"""Reporting utilities: build human-readable summaries and output artifacts."""

from __future__ import annotations

import json
from typing import List, Dict, Optional, Iterable

from .models import CanonicalRecord, ConsistencyResult


def build_llm_report_prompt(consistency: ConsistencyResult, canonical: CanonicalRecord) -> str:
    return (
        "Write a concise QA report summarizing inconsistencies and the chosen canonical values.\n"
        "Focus on actionable differences and reference source_ids when available.\n"
        "Data follows:\n"
        f"Consistency: {consistency.model_dump_json(indent=2)}\n"
        f"Canonical: {canonical.model_dump_json(indent=2)}"
    )


def _ordered_fields(fields: Dict[str, object], field_order: Optional[Iterable[str]]) -> List[str]:
    if not field_order:
        return list(fields.keys())
    seen = set()
    ordered = []
    for f in field_order:
        if f in fields and f not in seen:
            ordered.append(f)
            seen.add(f)
    for f in fields.keys():
        if f not in seen:
            ordered.append(f)
            seen.add(f)
    return ordered


def build_field_order_from_schemas(schemas: Dict[str, Dict]) -> List[str]:
    """Flatten sections.yaml ordering into a field sequence."""
    order = []
    seen = set()
    for section in schemas.values():
        for f in section.get("fields", {}).keys():
            if f not in seen:
                order.append(f)
                seen.add(f)
    return order


def render_text_report(
    consistency: ConsistencyResult,
    canonical: CanonicalRecord,
    field_order: Optional[Iterable[str]] = None,
) -> str:
    lines: List[str] = []
    lines.append(f"Consistency status: {consistency.status}")
    if consistency.diffs:
        lines.append("Inconsistencies:")
        for diff in consistency.diffs:
            lines.append(f"- {diff.field}: {json.dumps(diff.values)} -> suggested {diff.suggested_value} ({diff.rationale})")
    else:
        lines.append("All fields consistent.")
    lines.append("\nCanonical record:")
    ordered = _ordered_fields(canonical.fields, field_order)
    for key in ordered:
        value = canonical.fields.get(key)
        if value is None:
            continue
        prov = ", ".join(canonical.provenance.get(key, []))
        lines.append(f"- {key}: {value} [from: {prov}]")
    return "\n".join(lines)


def render_pdf_report(
    consistency: ConsistencyResult,
    canonical: CanonicalRecord,
    output_path: str,
    field_tags: Optional[Dict[str, object]] = None,
    field_order: Optional[Iterable[str]] = None,
):
    """
    Render a simple human-friendly PDF report.
    """
    try:
        from fpdf import FPDF
    except ImportError as e:
        raise ImportError("fpdf2 is required for PDF rendering. Install from requirements.txt") from e

    # Try to load a Unicode font (system installed or bundled) so that Korean/Unicode renders correctly.
    def _choose_font():
        from pathlib import Path

        candidates = [
            r"C:\Windows\Fonts\malgun.ttf",
            r"C:\Windows\Fonts\malgunbd.ttf",
            r"C:\Windows\Fonts\NanumGothic.ttf",
            r"C:\Windows\Fonts\NanumGothicBold.ttf",
            r"C:\Windows\Fonts\gulim.ttc",
            r"/usr/share/fonts/truetype/custom/NanumGothic.ttf",
            r"/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
            r"/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
            r"/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            r"/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        ]
        for p in candidates:
            if Path(p).exists():
                return Path(p)
        return None

    font_path = _choose_font()
    font_family = "Helvetica"

    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.set_left_margin(10)
    pdf.set_right_margin(10)
    pdf.add_page()
    PAGE_WIDTH = pdf.w - pdf.l_margin - pdf.r_margin
    if font_path:
        font_family = "UniFont"
        # register once for normal/bold (using same TTF)
        pdf.add_font(font_family, "", str(font_path), uni=True)
        pdf.add_font(font_family, "B", str(font_path), uni=True)
    # Helpers to avoid font errors with non-Unicode fonts
    # use small-ish fonts to maximize available width
    FONT_BIG = 12
    FONT_BODY = 9
    FONT_SUB = 8

    def _set_font(style: str = "", size: int = FONT_BODY):
        try:
            pdf.set_font(font_family, style, size)
        except Exception:
            pdf.set_font("Helvetica", style, size)

    def _txt(text: str) -> str:
        if font_path:
            return text
        # fallback: strip unsupported chars to avoid exceptions
        return text.encode("latin-1", errors="replace").decode("latin-1")

    def _render_dict(d: dict, prefix: str = "") -> List[str]:
        lines = []
        for k, v in d.items():
            if isinstance(v, dict):
                lines.append(f"{prefix}{k}:")
                lines.extend(_render_dict(v, prefix=f"{prefix}    "))
            elif isinstance(v, list):
                lines.append(f"{prefix}{k}:")
                lines.extend(_render_value_lines(v, prefix=f"{prefix}    "))
            else:
                lines.append(f"{prefix}{k}: {v}")
        return lines

    def _render_value_lines(val, prefix: str = "") -> List[str]:
        lines = []
        if isinstance(val, list):
            if all(isinstance(x, dict) for x in val):
                for idx, row in enumerate(val, 1):
                    lines.append(f"{prefix}- 항목 {idx}:")
                    lines.extend(_render_dict(row, prefix=f"{prefix}    "))
            else:
                joined = ", ".join(str(x) for x in val)
                lines.append(f"{prefix}- {joined}")
        elif isinstance(val, dict):
            lines.extend(_render_dict(val, prefix=prefix))
        else:
            lines.append(f"{prefix}{val}")
        return lines

    def _write_wrapped(text: str, h: int = 5):
        # break overly long tokens to avoid width errors; allow longer lines to reduce wrapping
        max_len = 150
        for raw_line in text.splitlines():
            line = raw_line
            while len(line) > max_len:
                chunk, line = line[:max_len], line[max_len:]
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(PAGE_WIDTH, h, _txt(chunk))
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(PAGE_WIDTH, h, _txt(line if line else " "))
            pdf.set_x(pdf.l_margin)

    def _compact_lines(val) -> List[str]:
        """Return compact, one-line-per-item strings for diff display."""

        def join_kv(d: dict) -> str:
            return ", ".join(f"{k}={v}" for k, v in d.items())

        def pick_ident(d: dict, fallback):
            # Prefer the first scalar value as identifier; otherwise use the running index.
            for k, v in d.items():
                if not isinstance(v, (dict, list)):
                    return v
            return fallback

        if isinstance(val, list):
            if all(isinstance(x, dict) for x in val):
                lines = []
                for idx, row in enumerate(val, 1):
                    ident = pick_ident(row, idx)
                    rest = {k: v for k, v in row.items() if not (isinstance(v, (dict, list)) is False and v == ident)}
                    line = f"항목 {idx}({ident}): " + join_kv(rest) if rest else f"항목 {idx}({ident})"
                    lines.append(line)
                return lines if lines else ["-"]
            return [", ".join(str(x) for x in val)]
        if isinstance(val, dict):
            return [join_kv(val)]
        if val is None:
            return ["(값 없음)"]
        return [str(val)]

    _set_font("B", FONT_BIG + 2)
    pdf.set_x(pdf.l_margin)
    pdf.cell(PAGE_WIDTH, 10, _txt("정합 보고서"), ln=1)

    # Canonical fields
    _set_font("B", FONT_BIG)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(PAGE_WIDTH, 8, _txt("정합 데이터"))
    _set_font(size=FONT_BODY)
    ordered_fields = _ordered_fields(canonical.fields, field_order)
    for field in ordered_fields:
        value = canonical.fields.get(field)
        if value is None:
            continue
        tags = None
        if field_tags and field in field_tags:
            tags = field_tags[field]
        display_name = field[6:] if field.startswith("sheet_") else field
        _set_font("B", FONT_BODY)
        _write_wrapped(f"- {display_name}", h=6)
        _set_font(size=FONT_SUB)
        for line in _render_value_lines(value, prefix="    "):
            _write_wrapped(line, h=5)
        if tags:
            if isinstance(tags, dict):
                _write_wrapped("  태그:", h=5)
                for k, v in tags.items():
                    if isinstance(v, list):
                        _write_wrapped(f"    {k}: {', '.join(v)}", h=5)
                    else:
                        _write_wrapped(f"    {k}: {v}", h=5)
            elif isinstance(tags, list):
                _write_wrapped(f"  태그: {', '.join(tags)}", h=5)
            else:
                _write_wrapped(f"  태그: {tags}", h=5)
        prov = canonical.provenance.get(field, [])
        if prov:
            _write_wrapped(f"  출처: {', '.join(prov)}", h=5)

    pdf.ln(4)
    # avoid clipping at page bottom for the consistency block
    if pdf.get_y() + 30 > pdf.page_break_trigger:
        pdf.add_page()
    # Consistency summary (placed after canonical for readability)
    _set_font("B", FONT_BIG)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(PAGE_WIDTH, 8, _txt(f"정합성 상태: {consistency.status}"))
    if consistency.diffs:
        for diff in consistency.diffs:
            _set_font("B", FONT_BODY)
            _write_wrapped(f"- {diff.field} (불일치)", h=6)
            _set_font(size=FONT_SUB)
            if isinstance(diff.values, dict):
                for src, val in diff.values.items():
                    lines = _compact_lines(val)
                    _write_wrapped(f"  {src}:", h=5)
                    for line in lines:
                        _write_wrapped(f"    {line}", h=5)
            else:
                _write_wrapped(f"  값: {diff.values}", h=5)
            if diff.suggested_value is not None:
                _write_wrapped("  제안 값:", h=5)
                for line in _compact_lines(diff.suggested_value):
                    _write_wrapped(f"    {line}", h=5)
            if diff.rationale:
                _write_wrapped(f"  선택 이유: {diff.rationale}", h=5)
    else:
        _set_font("B", FONT_BODY)
        pdf.set_x(pdf.l_margin)
        pdf.cell(PAGE_WIDTH, 6, _txt("모든 필드가 일치했습니다."), ln=1)

    pdf.output(output_path)


def tag_canonical_fields(canonical: CanonicalRecord) -> list:
    """
    Build a tagged view of canonical fields for UI cards.
    Tags are inferred via simple rules on field names; adjust as needed.
    """
    tag_map = {
        "일반 정보": {"제품명", "제품코드", "내부제품코드", "브랜드명", "제품분류_대분류", "제품분류_소분류", "제조국가", "유통기한"},
        "영양·단위": {
            "에너지_kcal",
            "에너지_kJ",
            "탄수화물_g",
            "당류_g",
            "단백질_g",
            "지방_g",
            "포화지방_g",
            "나트륨_mg",
            "식염_g",
            "Brix",
            "pH",
        },
        "알레르겐": {"알레르기", "알레르기정보", "알레르기유발물질"},
        "첨가물·코드": {"원료코드_내부", "원료규격서목록", "원료목록", "배합표"},
        "표기·기한": {"제조일자", "최소보존기한", "내용량", "내용량값", "내용량표기형식"},
        "원산지·공장": {"원산지", "제조원", "제조국가"},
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
