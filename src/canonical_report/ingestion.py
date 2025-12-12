"""Deterministic document ingestion for PPTX / XLSX / DOCX."""

from __future__ import annotations

import os
from typing import Iterable, List
import re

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


def ingest_pdf(path: str, source_id: str) -> List[RawBlock]:
    fitz = _require_module("fitz")
    doc = fitz.open(path)
    blocks: List[RawBlock] = []
    for page_idx in range(len(doc)):
        page = doc[page_idx]
        loc = Location(page=page_idx + 1)
        # full page text block to allow JSON or multi-block parsing
        try:
            full_text = (page.get_text() or "").strip()
            if full_text:
                blocks.append(
                    RawBlock(
                        source_id=source_id,
                        file_type="pdf",
                        block_id=f"page{page_idx + 1}_full_text",
                        block_type="text",
                        text=full_text,
                        location=loc,
                    )
                )
        except Exception:
            pass
        try:
            text_blocks = page.get_text("blocks") or []
        except Exception:
            text_blocks = []
        for blk_idx, blk in enumerate(text_blocks, start=1):
            if len(blk) < 5:
                continue
            text = (blk[4] or "").strip()
            if not text:
                continue
            blocks.append(
                RawBlock(
                    source_id=source_id,
                    file_type="pdf",
                    block_id=f"page{page_idx + 1}_block{blk_idx}_text",
                    block_type="text",
                    text=text,
                    location=loc,
                )
            )
        tables = []
        try:
            tables = page.find_tables()
        except Exception:
            tables = []
        for tbl_idx, tbl in enumerate(tables, start=1):
            try:
                data = tbl.extract()
                header = data.headers or []
                rows = data.rows or []
                merged_rows = []
                if header:
                    merged_rows.append([("" if h is None else str(h)).strip() for h in header])
                for row in rows:
                    merged_rows.append([("" if c is None else str(c)).strip() for c in row])
                blocks.append(
                    RawBlock(
                        source_id=source_id,
                        file_type="pdf",
                        block_id=f"page{page_idx + 1}_table{tbl_idx}",
                        block_type="table",
                        rows=merged_rows,
                        location=loc,
                    )
                )
            except Exception:
                continue
    return blocks


def ingest_txt(path: str, source_id: str) -> List[RawBlock]:
    blocks: List[RawBlock] = []
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        content = fh.read()
    paragraphs = re.split(r"\n\s*\n", content)
    for idx, para in enumerate(paragraphs, start=1):
        text = para.strip()
        if not text:
            continue
        blocks.append(
            RawBlock(
                source_id=source_id,
                file_type="txt",
                block_id=f"paragraph_{idx}",
                block_type="text",
                text=text,
                location=Location(paragraph_index=idx),
            )
        )
    return blocks


def ingest_csv(path: str, source_id: str) -> List[RawBlock]:
    import csv
    
    # Generate cleaner block_id from filename
    # 1. Remove UUID prefix or Numeric prefix (timestamp) if present
    # Matches standard UUIDs (32-36 chars) OR pure number sequences followed by underscore
    clean_name = re.sub(r'^([a-fA-F0-9\-]{32,36}|\d+)_', '', source_id)
    # 2. Remove extension
    clean_name = os.path.splitext(clean_name)[0]
    # 3. Use as block_id (fallback to "csv_content" if empty)
    block_id = clean_name if clean_name else "csv_content"

    blocks: List[RawBlock] = []
    rows = []
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:  # utf-8-sig to handle BOM
            reader = csv.reader(fh)
            for row in reader:
                rows.append([cell.strip() if cell else None for cell in row])
    except UnicodeDecodeError:
         # Fallback to cp949 for Korean legacy files if utf-8 fails
        with open(path, "r", encoding="cp949") as fh:
            reader = csv.reader(fh)
            for row in reader:
                rows.append([cell.strip() if cell else None for cell in row])

    if rows:
        blocks.append(
            RawBlock(
                source_id=source_id,
                file_type="csv",
                block_id=block_id,
                block_type="table",
                rows=rows,
                location=Location(note="csv_full_table"),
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
        elif ext in (".pdf",):
            all_blocks.extend(ingest_pdf(path, source_id))
        elif ext in (".txt",):
            all_blocks.extend(ingest_txt(path, source_id))
        elif ext in (".csv",):
            all_blocks.extend(ingest_csv(path, source_id))
        else:
            raise ValueError(f"Unsupported file type: {path}")
    return all_blocks
