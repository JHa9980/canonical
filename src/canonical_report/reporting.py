"""Reporting utilities: build human-readable summaries and output artifacts using ReportLab."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List, Dict, Optional, Iterable, Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, LongTable

from .models import CanonicalRecord, ConsistencyResult


def build_llm_report_prompt(consistency: ConsistencyResult, canonical: CanonicalRecord) -> str:
    return (
        "Write a concise QA report summarizing inconsistencies and the chosen canonical values.\n"
        "Focus on actionable differences and reference source_ids when available.\n"
        "Data follows:\n"
        f"Consistency: {consistency.model_dump_json(indent=2)}\n"
        f"Canonical: {canonical.model_dump_json(indent=2)}"
    )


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


def _register_font() -> str:
    """Registers the NanumGothic font and returns the font name."""
    font_name = "NanumGothic"
    # Try to locate the font in typical project locations
    base_dir = Path(__file__).resolve().parent.parent.parent
    font_path = base_dir / "fonts" / "NanumGothic.ttf"
    
    if not font_path.exists():
        candidates = [
            r"C:\\Windows\\Fonts\\NanumGothic.ttf",
            r"/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
            r"/usr/share/fonts/truetype/custom/NanumGothic.ttf", # Added Docker path
        ]
        for c in candidates:
            if os.path.exists(c):
                font_path = Path(c)
                break
    
    if font_path.exists():
        try:
            pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
            return font_name
        except Exception:
            pass
            
    return "Helvetica"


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
    ordered = list(canonical.fields.keys())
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
):
    """
    Render a human-friendly PDF report using ReportLab.
    """
    font_name = _register_font()
    
    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        rightMargin=15 * mm,
        leftMargin=15 * mm,
        topMargin=10 * mm,  # Reduced margins
        bottomMargin=10 * mm
    )
    
    styles = getSampleStyleSheet()
    
    # Define Custom Styles
    style_title = ParagraphStyle(
        'CustomTitle',
        parent=styles['Title'],
        fontName=font_name,
        fontSize=24,
        leading=30,
        spaceAfter=10,
        textColor=colors.HexColor("#2C3E50")
    )
    
    style_h2 = ParagraphStyle(
        'CustomH2',
        parent=styles['Heading2'],
        fontName=font_name,
        fontSize=16,
        leading=20,
        spaceBefore=15,
        spaceAfter=10,
        textColor=colors.HexColor("#34495E"),
        borderPadding=5,
        borderColor=colors.HexColor("#BDC3C7"),
        borderWidth=0,
        backColor=None
    )

    style_normal = ParagraphStyle(
        'CustomNormal',
        parent=styles['Normal'],
        fontName=font_name,
        fontSize=10,
        leading=14
    )
    
    style_cell = ParagraphStyle(
        'CellText',
        parent=styles['Normal'],
        fontName=font_name,
        fontSize=9,
        leading=13
    )

    style_diff_header = ParagraphStyle(
        'DiffHeader',
        parent=styles['Normal'],
        fontName=font_name,
        fontSize=11,
        leading=14,
        textColor=colors.white,
        backColor=colors.HexColor("#34495E"),
        borderPadding=4,
        spaceAfter=2
    )
    
    story = []
    
    # 1. Title
    story.append(Paragraph("데이터 정합성 분석 리포트", style_title))
    story.append(Spacer(1, 5 * mm))
    
    # 2. Consistency Status Banner
    status_text = "정합성 상태: " + consistency.status
    status_color = colors.HexColor("#27AE60") if consistency.status == "CONSISTENT" else colors.HexColor("#C0392B")
    bg_color = colors.HexColor("#E8F8F5") if consistency.status == "CONSISTENT" else colors.HexColor("#FADBD8")
    
    status_paragraph = Paragraph(
        f"<b>{status_text}</b>",
        ParagraphStyle(
            'Status',
            parent=style_normal,
            fontSize=12,
            textColor=status_color,
            backColor=bg_color,
            borderPadding=10,
            alignment=1 # Center
        )
    )
    story.append(status_paragraph)
    story.append(Spacer(1, 10 * mm))
    
    # 3. Canonical Fields Table
    story.append(Paragraph("1. 정합 데이터 (Canonical Data)", style_h2))
    
    table_data = [["필드명 (Field)", "값 (Value)", "태그 & 출처 (Tags & Source)"]]
    
    ordered_fields = list(canonical.fields.keys())
    
    for field in ordered_fields:
        value = canonical.fields.get(field)
        if value is None:
            continue
            
        display_name = field[6:] if field.startswith("sheet_") else field
        
        meta_info = []
        if field_tags and field in field_tags:
            tags = field_tags[field]
            if isinstance(tags, list) and tags:
                # Simple field with direct tags
                meta_info.append(f"<font color='#2980B9'><b>[태그]</b></font> {', '.join(tags)}")
            elif isinstance(tags, dict) and tags:
                # Complex field with nested tags per key
                meta_info.append(f"<font color='#2980B9'><b>[태그]</b></font>")
                for sub_key, sub_tags in tags.items():
                    if isinstance(sub_tags, list) and sub_tags:
                        joined_sub = ", ".join(sub_tags)
                        meta_info.append(f"&nbsp;&nbsp;{sub_key}: {joined_sub}")
                    elif isinstance(sub_tags, list): # Empty list
                        pass
                    else: 
                        # Fallback for unexpected structure
                        meta_info.append(f"&nbsp;&nbsp;{sub_key}: {sub_tags}")
                
        prov = canonical.provenance.get(field, [])
        if prov:
            short_prov = [p.split('/')[-1] for p in prov]
            meta_info.append(f"<font color='#7F8C8D'><b>[출처]</b></font> {', '.join(short_prov)}")
            
        meta_str = "<br/>".join(meta_info)
        
        # Flatten value into multiple rows to avoid giant cells
        value_rows = _flatten_value_to_rows(value)
        
        for idx, val_row_content in enumerate(value_rows):
            # First row: Show Field Name and Meta Info
            if idx == 0:
                col1 = Paragraph(f"<b>{display_name}</b>", style_cell)
                col3 = Paragraph(meta_str, style_cell)
            else:
                col1 = ""
                col3 = ""
            
            # val_row_content is a list of strings (lines) for this row
            # Join them or use single paragraph. Usually flattened rows are small enough for one Paragraph.
            col2 = [Paragraph(line, style_cell) for line in val_row_content]
            
            table_data.append([col1, col2, col3])

    # ... (inside render_pdf_report, after building table_data) ...

    if len(table_data) > 1:
        # Dynamic Table Styling for "Merged" look
        # We want to remove horizontal lines between rows of the same field
        # while keeping lines between different fields.
        
        style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#ECF0F1")),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor("#2C3E50")),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('FONTNAME', (0, 0), (-1, -1), font_name),
            ('FONTSIZE', (0, 0), (-1, 0), 10),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.white),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            
            # Vertical lines for structure
            ('LINEBEFORE', (0, 0), (0, -1), 0.5, colors.HexColor("#BDC3C7")),
            ('LINEAFTER', (0, 0), (0, -1), 0.5, colors.HexColor("#BDC3C7")),
            ('LINEAFTER', (1, 0), (1, -1), 0.5, colors.HexColor("#BDC3C7")),
            ('LINEAFTER', (2, 0), (2, -1), 0.5, colors.HexColor("#BDC3C7")),
            
            # Header line
            ('LINEABOVE', (0, 0), (-1, 0), 0.5, colors.HexColor("#BDC3C7")),
            ('LINEBELOW', (0, 0), (-1, 0), 0.5, colors.HexColor("#BDC3C7")),
        ]

        # Iterate rows to determine where to draw horizontal separators
        for i, row in enumerate(table_data):
            if i == 0: continue # Header already handled
            
            # Check if this row starts a new field (col1 is not empty/string)
            is_new_field = False
            col1 = row[0]
            if isinstance(col1, Paragraph):
                is_new_field = True
            elif isinstance(col1, str) and col1:
                is_new_field = True
                
            if is_new_field:
                # New Field: Draw line across ALL columns to separate from previous field
                style_cmds.append(('LINEABOVE', (0, i), (-1, i), 0.5, colors.HexColor("#BDC3C7")))
            else:
                # Continuation (Next List Item): Do NOT draw any line.
                # User wants no visible separation between list items [1] and [2].
                # They are physically split for pagination, but visually merged.
                pass
        
        # Bottom line of the table
        style_cmds.append(('LINEBELOW', (0, -1), (-1, -1), 0.5, colors.HexColor("#BDC3C7")))

        t = LongTable(table_data, colWidths=[50*mm, 80*mm, 50*mm], repeatRows=1)
        t.setStyle(TableStyle(style_cmds))
        story.append(t)
    else:
        story.append(Paragraph("데이터가 없습니다.", style_normal))

    story.append(Spacer(1, 10 * mm))

    # 4. Consistency Details
    story.append(Paragraph("2. 정합성 상세 (Consistency Details)", style_h2))
    
    warning_style = ParagraphStyle('Warn', parent=style_normal, textColor=colors.HexColor("#C0392B"))
    story.append(Paragraph("<b>※ 본 보고서의 정합 데이터는 자동화 로직에 의해 선정된 값입니다. 불일치 항목에 대한 검토 및 확인이 필요합니다.</b>", warning_style))
    story.append(Spacer(1, 5 * mm))

    diffs_ordered = consistency.diffs
    if canonical.fields:
        order_map = {f: i for i, f in enumerate(canonical.fields.keys())}
        diffs_ordered = sorted(
            consistency.diffs,
            key=lambda d: (order_map.get(d.field, 9999), d.field),
        )

    if not diffs_ordered:
        story.append(Paragraph("모든 필드가 일치합니다. (All fields are consistent)", style_normal))
    else:
        for diff in diffs_ordered:
            diff_block = []
            
            diff_block.append(Paragraph(f"<b>{diff.field}</b>", style_diff_header))
            
            # Rationale hidden as per user request
            # if diff.rationale:
            #    ...
            
            diff_block.append(Spacer(1, 2 * mm))

            sub_table_data = []
            sub_table_data.append([
                Paragraph("<b>출처 (Source)</b>", style_cell),
                Paragraph("<b>값 (Value Comparison)</b>", style_cell)
            ])
            
            # Suggested Value Row
            sugg_val_lines = _format_value_lines(diff.suggested_value)
            # Value in BLACK (default style), Label in GREEN
            sugg_flowables = [Paragraph(line, style_cell) for line in sugg_val_lines]
            
            sub_table_data.append([
                Paragraph("<font color='#27AE60'><b>제안 값 (Canonical)</b></font>", style_cell),
                sugg_flowables
            ])
            
            # Source Values
            if isinstance(diff.values, dict):
                for src, val in diff.values.items():
                    diff_html = _format_diff_recursive(val, diff.suggested_value)
                    
                    is_match = (val == diff.suggested_value)
                    src_label = src
                    
                    if not is_match:
                        src_label = f"<font color='#C0392B'><b>{src}</b></font>"
                        
                    sub_table_data.append([
                        Paragraph(src_label, style_cell),
                        Paragraph(diff_html, style_cell)
                    ])
            else:
                 sub_table_data.append([
                     Paragraph("Values", style_cell),
                     Paragraph(str(diff.values), style_cell)
                 ])

            t_diff = Table(sub_table_data, colWidths=[50*mm, 130*mm], splitByRow=0)
            t_diff.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#BDC3C7")),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#ECF0F1")),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 4),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))
            
            diff_block.append(t_diff)
            diff_block.append(Spacer(1, 6 * mm))
            
            story.append(KeepTogether(diff_block))

    doc.build(story)


def _flatten_value_to_rows(val: Any, level: int = 0) -> List[List[str]]:


    """


    Flattens complex values into multiple rows.


    Smart Logic:


    - Dict: Merges keys into one row, BUT splits into new rows if a value is a "Large List".


    - List: Splits items into separate rows.


    """


    indent_unit = "&nbsp;&nbsp;"


    indent = indent_unit * level


    rows: List[List[str]] = []





    if isinstance(val, dict):


        current_lines = []


        


        for k, v in val.items():


            key_part = f"<b>{k}</b>"


            


            # Check if value is a "Large List" that needs splitting


            # (List of dicts/lists)


            is_large_list = isinstance(v, list) and v and any(isinstance(x, (dict, list)) for x in v)


            


            if is_large_list:


                # 1. Flush accumulated simple lines first


                if current_lines:


                    rows.append(current_lines)


                    current_lines = []


                


                # 2. Add Key as a header row


                rows.append([f"{indent}{key_part}:"])


                


                # 3. Add list items as separate rows (recurse)


                # Pass list to _flatten logic which handles list splitting


                list_rows = _flatten_value_to_rows(v, level + 1)


                rows.extend(list_rows)


                


            else:


                # Simple value or nested dict -> Keep in current cell/row


                # We format it into lines and add to buffer


                if isinstance(v, (dict, list)) and v:


                    # Nested complex value (but not large list)


                    current_lines.append(f"{indent}{key_part}:")


                    sub_lines = _format_value_lines(v, level + 1)


                    current_lines.extend(sub_lines)


                else:


                    # Scalar


                    current_lines.append(f"{indent}{key_part}: {v}")


        


        # Flush any remaining lines


        if current_lines:


            rows.append(current_lines)


                


    elif isinstance(val, list):


        if not val:


            rows.append([f"{indent}(empty)"])


        elif any(isinstance(x, (dict, list)) for x in val):


            for i, item in enumerate(val, 1):


                header_line = f"{indent}<b>[{i}]</b>"


                


                # Recurse for item content


                item_rows = _flatten_value_to_rows(item, level + 1)


                


                if len(item_rows) == 1:


                    # Optimize: Combine header with single-row content


                    combined = [header_line] + item_rows[0]


                    rows.append(combined)


                else:


                    # Header then content rows


                    rows.append([header_line])


                    rows.extend(item_rows)


        else:


            # Simple list


            joined = ", ".join(str(x) for x in val)


            rows.append([f"{indent}{joined}"])


            


    else:


        rows.append([f"{indent}{val}"])


        


    return rows


def _format_value_lines(val: Any, level: int = 0) -> List[str]:
    """Legacy helper for diff table (still uses cell-internal formatting)."""
    # ... reused existing logic or simplified wrapper ...
    # We can just reuse _flatten_value_to_rows but flatten the result back to 1D list
    rows = _flatten_value_to_rows(val, level)
    flat = []
    for r in rows:
        flat.extend(r)
    return flat


def _format_diff_recursive(val: Any, ref: Any, level: int = 0) -> str:
    """
    Recursively compares `val` against `ref`.
    """
    indent_unit = "&nbsp;&nbsp;"
    indent = indent_unit * level
    
    if val == ref:
        return f"{indent}<font color='#27AE60'>✅ (일치)</font>"

    if isinstance(val, dict) and isinstance(ref, dict):
        lines = []
        all_keys = sorted(set(val.keys()) | set(ref.keys()))
        for k in all_keys:
            v_val = val.get(k)
            v_ref = ref.get(k)
            key_part = f"<b>{k}</b>"
            
            if k not in val:
                lines.append(f"{indent}{key_part}: <font color='#E74C3C'>[누락됨]</font>")
            elif k not in ref:
                lines.append(f"{indent}{key_part}: <font color='#E74C3C'>{v_val} (Unexpected)</font>")
            elif v_val == v_ref:
                pass 
                if isinstance(v_val, (dict, list)):
                     lines.append(f"{indent}{key_part}: <font color='#95A5A6'>(일치)</font>")
                else:
                     lines.append(f"{indent}{key_part}: {v_val}")
            else:
                if isinstance(v_val, (dict, list)) or isinstance(v_ref, (dict, list)):
                    content = _format_diff_recursive(v_val, v_ref, level + 1)
                    lines.append(f"{indent}{key_part}:<br/>{content}")
                else:
                    diff_str = f"<font color='#C0392B'><b>{v_val}</b></font> <font size='8' color='#7F8C8D'>(≠ {v_ref})</font>"
                    lines.append(f"{indent}{key_part}: {diff_str}")
        return "<br/>".join(lines)

    elif isinstance(val, list) and isinstance(ref, list):
        lines = []
        max_len = max(len(val), len(ref))
        for i in range(max_len):
            header = f"{indent}<b>[{i+1}]</b>"
            if i >= len(val):
                lines.append(f"{header} <font color='#E74C3C'>[누락됨]</font>")
            elif i >= len(ref):
                v_str = str(val[i]) # simplify for diff display
                lines.append(f"{header} <font color='#E74C3C'>{v_str} (추가됨)</font>")
            else:
                v_item = val[i]
                r_item = ref[i]
                if v_item == r_item:
                     lines.append(f"{header} <font color='#95A5A6'>(일치)</font>")
                else:
                    content = _format_diff_recursive(v_item, r_item, level + 1)
                    lines.append(f"{header}<br/>{content}")
        return "<br/>".join(lines)
    else:
        return f"{indent}<font color='#C0392B'><b>{val}</b></font> <font size='8' color='#7F8C8D'>(≠ {ref})</font>"