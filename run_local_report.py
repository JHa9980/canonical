"""
Local CLI runner to exercise the pipeline without FastAPI.
 - Loads OpenAI key from .env (OPENAI_API_KEY).
 - Ingests all docs in ./samples by default.
 - Runs LLM tagging/extraction, consistency check, canonical merge.
 - Saves JSON report + PDF into ./outputs/.
"""

import os
import sys
import json
from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv
from openai import OpenAI

# Add ./src to sys.path for local imports without installation.
PROJECT_ROOT = Path(__file__).resolve().parent
SRC_PATH = PROJECT_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))

from canonical_report.pipeline import extract_per_file, check_consistency, merge_canonical
from canonical_report import reporting
from canonical_report.structuring import load_section_schemas


load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))


def gpt_json(prompt: str) -> str:
    """Call gpt-4o-mini and enforce JSON output."""
    resp = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": "You are a careful extraction assistant. Reply ONLY with valid JSON."},
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    return resp.choices[0].message.content


def main():
    # 1) Pick input files (default: all docs in ./samples)
    sample_dir = PROJECT_ROOT / "samples"
    file_paths = sorted(
        [
            str(p)
            for p in sample_dir.iterdir()
            if p.is_file() and not p.name.startswith("~$")
            and p.suffix.lower() in {".pptx", ".ppt", ".xlsx", ".xlsm", ".xls", ".docx"}
        ]
    )
    if not file_paths:
        raise SystemExit("No input files found in ./samples. Pass your own paths by editing run_local_report.py.")

    # 2) LLM 기반 per-source 추출/태깅
    schemas = load_section_schemas("configs/sections.yaml")
    field_order = reporting.build_field_order_from_schemas(schemas)

    extracted = extract_per_file(
        file_paths=file_paths,
        schemas_path="configs/sections.yaml",
        tagging_llm=gpt_json,
        extraction_llm=gpt_json,
    )

    # 3) 정합성 검증 (비LLM)
    consistency_result = check_consistency(extracted["per_source_fields"])

    # 4) 캐노니컬 병합 (비LLM)
    canonical = merge_canonical(
        extracted["per_source_fields"],
        provenance_map=extracted["per_source_provenance"],
    )

    # 5) 텍스트/파일 출력
    outputs_dir = PROJECT_ROOT / "outputs"
    outputs_dir.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    # per-source 추출 결과
    per_source_dir = outputs_dir / "per-source"
    per_source_dir.mkdir(exist_ok=True)
    extracted_path = per_source_dir / f"extracted_{ts}.json"
    with open(extracted_path, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "per_source_fields": extracted["per_source_fields"],
                "per_source_provenance": extracted["per_source_provenance"],
            },
            fh,
            ensure_ascii=False,
            indent=2,
        )

    # canonical/consistency 요약
    report_path = outputs_dir / f"report_{ts}.json"
    text_report = reporting.render_text_report(consistency_result, canonical, field_order=field_order)
    payload = {
        "consistency": consistency_result.model_dump(),
        "canonical": canonical.model_dump(),
        "report_text": text_report,
    }
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    # PDF 보고서 (임시 저장: outputs/temp)
    temp_dir = outputs_dir / "temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = temp_dir / f"report_{ts}.pdf"
    try:
        reporting.render_pdf_report(consistency_result, canonical, str(pdf_path), field_order=field_order)
        pdf_msg = f"PDF saved: {pdf_path}"
    except Exception as e:
        pdf_msg = f"PDF generation failed: {e}"

    print("=== Local run completed ===")
    print(f"inputs: {file_paths}")
    print(f"per-source: {extracted_path}")
    print(f"report json: {report_path}")
    print(pdf_msg)
    print("\nText report preview:\n")
    print(text_report)


if __name__ == "__main__":
    main()
