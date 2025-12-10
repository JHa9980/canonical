# Canonical Report Pipeline

PPTX / XLSX / DOCX 문서에서 제품 정보를 추출→정합성 검증→캐노니컬 레코드와 PDF 보고서를 만드는 파이프라인입니다.  
LLM은 “태깅/부분 추출”에만 사용하고, 비교·병합·보고서 생성은 결정적으로 수행합니다.

---
## 1. 동작 흐름
1) **Ingestion (비 LLM)**: PPTX 슬라이드/도형/표, XLSX 시트, DOCX 문단/표를 `raw_blocks`로 추출하고 `source_id`, `block_id`로 출처를 남깁니다.  
2) **Structuring (LLM)**: 블록을 섹션/필드로 태깅하고, 섹션별 소규모 스키마만 추출(null 허용, 환각 억제).  
3) **Consistency (비 LLM)**: 필드별 비교(tolerance 지원), dict/list-of-dict는 실제 다른 서브키만 남기도록 노이즈 제거.  
4) **Canonical (비 LLM)**: 매핑/공통/원본 필드를 모두 합쳐 최종 값·출처 생성. 불일치 시 `resolution_policy=best_effort`.  
5) **Tagging (LLM+휴리스틱)**: 고정 6태그(일반 정보, 영양·단위, 알레르겐, 첨가물·코드, 표기·기한, 원산지·공장)를 필드/행 단위로 부여.  
6) **Reporting**: JSON 요약(`report_*.json`) + 사람이 읽기 쉬운 PDF(`outputs/temp/report_{timestamp}_{uuid8}.pdf`).

---
## 2. 디렉터리/파일
- `configs/sections.yaml` : 섹션/필드 정의 및 LLM 힌트  
- `src/canonical_report/ingestion.py` : PPTX/XLSX/DOCX → raw_blocks  
- `src/canonical_report/structuring.py` : 태깅/추출 프롬프트, 응답 정규화  
- `src/canonical_report/consistency.py` : 값 비교, diff 생성, 캐노니컬 생성  
- `src/canonical_report/reporting.py` : 텍스트/PDF 리포트 생성  
- `src/canonical_report/api.py` : FastAPI 엔드포인트(`/extract`, `/consistency`, `/canonical`)  
- `run_local_report.py` : 로컬 CLI 실행 스크립트(샘플 자동 실행)  
- `outputs/`  
  - `per-source/` : per-source 추출 JSON  
  - `report_*.json` : 정합/캐노니컬 요약  
  - `temp/` : PDF 임시 저장(승인/거절 플로우 시 여기서 삭제 권장)  
- `examples/outputs/` : 예시 응답 JSON  

---
## 3. 설치
```bash
pip install -r requirements.txt
```
.env에 `OPENAI_API_KEY=...` 설정.

---
## 4. 로컬 실행 (샘플)
```bash
python run_local_report.py
```
- 입력: `./samples` 내 PPTX/XLSX/DOCX 자동 사용  
- 출력: `outputs/per-source/extracted_<ts>.json`, `outputs/report_<ts>.json`, `outputs/temp/report_<ts>.pdf`

---
## 5. REST API
```bash
PYTHONPATH=./src uvicorn canonical_report.api:app --reload
```
Swagger: `http://localhost:8000/docs`

### /extract (POST)
- 입력 (multipart): `files`(여러 PPTX/XLSX/DOCX 업로드), `schemas_path`(form, 기본 `configs/sections.yaml`)  
- 출력: `per_source_fields`, `per_source_provenance` (LLM 추출 결과)

### /consistency (POST)
- 입력: `/extract` 결과 JSON  
- 출력: `mapping`(LLM 매핑), `consistency`(status, diffs) — 실제 다른 서브키만 남김

### /canonical (POST)
- 입력: `/extract` 결과 JSON  
- 출력: `mapping`, `consistency`, `canonical`, `field_tags`, `pdf_report`, `pdf_error`  
  - `canonical.fields`: 매핑/공통 필드 포함, 가능한 모든 값 병합  
  - `field_tags`: 6개 고정 태그를 필드/행 단위로 부여  
  - `pdf_report`: `outputs/temp/...` 임시 PDF 경로, `pdf_error`: 실패 시 메시지

---
## 6. 태그 규칙 (6개 고정)
- `일반 정보`, `영양·단위`, `알레르겐`, `첨가물·코드`, `표기·기한`, `원산지·공장`  
- LLM 실패 시 키워드 휴리스틱으로 보완

---
## 7. PDF 임시 저장/승인 플로우
- `/canonical` 호출 시 PDF를 `outputs/temp/report_{timestamp}_{uuid8}.pdf`에 임시 저장  
- 승인 시 외부 저장소/DB로 옮기고 temp 파일 삭제 권장  
- Pod/컨테이너 환경에서는 `outputs/temp`가 로컬이므로 영구 보관이 필요하면 볼륨 마운트나 외부 스토리지 업로드 필요

---
## 8. 예시 파일
- /extract 입력 예시: `examples\input\lemon_ingredients.pptx`, `examples\input\lemon_product_base.docx`, `examples\input\product_data.xlsx`, `examples\input\consistency_check.docx`
- /extract 추출 예시: `examples/output/extract_output.json`
- 정합/캐노니컬 예시: `examples/outputs/consistency_output.json`, `examples/outputs/canonical_output.json`

---
## 9. 주의사항
- 의존성: `python-pptx`, `openpyxl`, `python-docx`, `fpdf2` 등은 `pip install -r requirements.txt`로 설치  
- LLM 응답은 JSON만 허용하도록 프롬프트/response_format 설정  
- diff는 “실제 다른 부분만” 남도록 후처리해 노이즈 최소화

---
## Docker (FastAPI)
```bash
docker build -t canonical-report:local .
docker run -p 8000:8000 -e OPENAI_API_KEY=... canonical-report:local
```
- 기본 포트 8000, `GET /health` 헬스 체크 제공.
