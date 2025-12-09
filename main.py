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

from canonical_report.pipeline import (
    extract_per_file,
    check_consistency,
    merge_canonical,
)
from canonical_report import reporting

# Load API key from .env into environment (expects OPENAI_API_KEY=...).
load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))


def gpt4o_json(prompt: str) -> str:
    """
    Call gpt-4o-mini with strict JSON response format for both tagging and extraction prompts.
    """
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


if __name__ == "__main__":
    # samples 폴더 내 모든 문서를 기본 대상으로 처리
    sample_dir = PROJECT_ROOT / "samples"
    file_paths = sorted(
        [
            str(p)
            for p in sample_dir.iterdir()
            if p.is_file()
            and not p.name.startswith("~$")  # skip temp/lock files
            and p.suffix.lower() in {".pptx", ".ppt", ".xlsx", ".xlsm", ".xls", ".docx"}
        ]
    )

    # 1) LLM 기반 추출 (per-source)
    extracted = extract_per_file(
        file_paths=file_paths,
        schemas_path="configs/sections.yaml",
        tagging_llm=gpt4o_json,
        extraction_llm=gpt4o_json,
    )

    # 2) 정합성 검증 (LLM 없음)
    consistency_result = check_consistency(extracted["per_source_fields"], tolerance={"energy_kcal": 1.0})

    # 3) 병합 (LLM 없음)
    canonical = merge_canonical(
        extracted["per_source_fields"],
        provenance_map=extracted["per_source_provenance"],
        tolerance={"energy_kcal": 1.0},
        priority=None,
    )

    # 4) 리포트
    text_report = reporting.render_text_report(consistency_result, canonical)
    print(text_report)
    print("\nPrompt for LLM QA report:\n", reporting.build_llm_report_prompt(consistency_result, canonical))

    # Persist outputs with timestamp
    outputs_dir = PROJECT_ROOT / "outputs"
    outputs_dir.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 4-1) per-source 추출 결과 저장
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

    # 4-2) canonical/consistency 저장 (None 필드는 제거)
    report_path = outputs_dir / f"report_{ts}.json"
    canonical_filtered_fields = {
        k: v for k, v in canonical.fields.items() if v is not None and k != "value"
    }
    canonical_filtered_prov = {k: canonical.provenance.get(k, []) for k in canonical_filtered_fields.keys()}
    payload = {
        "consistency": consistency_result.model_dump(),
        "canonical": {
            **canonical.model_dump(),
            "fields": canonical_filtered_fields,
            "provenance": canonical_filtered_prov,
        },
        "report_text": text_report,
    }
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)

    print(f"\nSaved per-source to {extracted_path}")
    print(f"Saved canonical report to {report_path}")
