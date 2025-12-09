"""Deterministic document ingestion for PPTX / XLSX / DOCX."""

from __future__ import annotations

import os
from typing import Iterable, List

from .models import Location, RawBlock


def _require_module(name: str):
    try:
        return __import__(name)
    except ImportError as exc:
        raise ImportError(
            f"Missing dependency '{name}'. Install requirements.txt before running ingestion."
        ) from exc


def ingest_pptx(path: str, source_id: str) -> List[RawBlock]:
    pptx = _require_module("pptx")
    prs = pptx.Presentation(path)
    blocks: List[RawBlock] = []
    for slide_idx, slide in enumerate(prs.slides, start=1):
        for shape_idx, shape in enumerate(slide.shapes, start=1):
            loc = Location(slide=slide_idx, shape_index=shape_idx)
            if hasattr(shape, "has_text_frame") and shape.has_text_frame:
                text = shape.text.strip()
                if text:
                    blocks.append(
                        RawBlock(
                            source_id=source_id,
                            file_type="pptx",
                            block_id=f"slide{slide_idx}_shape{shape_idx}_text",
                            block_type="text",
                            text=text,
                            location=loc,
                        )
                    )
            if shape.has_table:
                rows = []
                for row in shape.table.rows:
                    rows.append([cell.text.strip() for cell in row.cells])
                blocks.append(
                    RawBlock(
                        source_id=source_id,
                        file_type="pptx",
                        block_id=f"slide{slide_idx}_shape{shape_idx}_table",
                        block_type="table",
                        rows=rows,
                        location=loc,
                    )
                )
    return blocks


def ingest_xlsx(path: str, source_id: str) -> List[RawBlock]:
    openpyxl = _require_module("openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True)
    blocks: List[RawBlock] = []
    for sheet in wb.sheetnames:
        ws = wb[sheet]
        max_row = ws.max_row or 0
        max_col = ws.max_column or 0
        rows = []
        for r in ws.iter_rows(min_row=1, max_row=max_row, min_col=1, max_col=max_col):
            rows.append([cell.value for cell in r])
        if max_row > 0 and max_col > 0:
            end_coord = ws.cell(row=max_row, column=max_col).coordinate
            cell_range = f"A1:{end_coord}"
        else:
            cell_range = "A1"
        loc = Location(sheet=sheet, cell_range=cell_range)
        blocks.append(
            RawBlock(
                source_id=source_id,
                file_type="xlsx",
                block_id=f"sheet_{sheet}",
                block_type="table",
                rows=rows,
                location=loc,
                context={"sheet_title": ws.title},
            )
        )
    return blocks


def ingest_docx(path: str, source_id: str) -> List[RawBlock]:
    docx = _require_module("docx")
    document = docx.Document(path)
    blocks: List[RawBlock] = []
    paragraphs_text: List[str] = []
    for idx, paragraph in enumerate(document.paragraphs, start=1):
        text = paragraph.text.strip()
        if text:
            paragraphs_text.append(text)
            blocks.append(
                RawBlock(
                    source_id=source_id,
                    file_type="docx",
                    block_id=f"paragraph_{idx}",
                    block_type="text",
                    text=text,
                    location=Location(paragraph_index=idx),
                )
            )
    for tbl_idx, table in enumerate(document.tables, start=1):
        rows = []
        for row in table.rows:
            rows.append([cell.text.strip() for cell in row.cells])
        blocks.append(
            RawBlock(
                source_id=source_id,
                file_type="docx",
                block_id=f"table_{tbl_idx}",
                block_type="table",
                rows=rows,
                location=Location(page=None, note=f"table_index:{tbl_idx}"),
            )
        )
    # 전체 문단을 하나로 묶은 블록 추가 (JSON/목록 형태 파악 용이)
    if paragraphs_text:
        blocks.append(
            RawBlock(
                source_id=source_id,
                file_type="docx",
                block_id="document_full_text",
                block_type="text",
                text="\n".join(paragraphs_text),
                location=Location(note="aggregated_docx_text"),
            )
        )
    return blocks


def ingest_documents(paths: Iterable[str]) -> List[RawBlock]:
    """Dispatch ingestion based on file extension."""
    all_blocks: List[RawBlock] = []
    for path in paths:
        ext = os.path.splitext(path)[1].lower()
        source_id = os.path.basename(path)
        if source_id.startswith("~$"):
            # skip temp/lock files
            continue
        if ext in (".pptx", ".ppt"):
            all_blocks.extend(ingest_pptx(path, source_id))
        elif ext in (".xlsx", ".xlsm", ".xls"):
            all_blocks.extend(ingest_xlsx(path, source_id))
        elif ext in (".docx",):
            all_blocks.extend(ingest_docx(path, source_id))
        else:
            raise ValueError(f"Unsupported file type: {path}")
    return all_blocks
