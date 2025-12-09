# Canonical Report Pipeline

LLM을 최소화하면서 PPTX/XLSX/DOCX에서 제품 정보를 추출·정합성 검증·캐노니컬 통합·태깅까지 수행하는 파이프라인입니다. CLI/REST API 모두 지원합니다.

## 핵심 개념
- **Ingestion(비LLM)**: PPTX 슬라이드/도형/표, XLSX 시트/셀/표, DOCX 문단/표를 `raw_blocks`로 추출하고 provenance(출처)를 보존.
- **Structuring(LLM)**: 블록 태깅 → 섹션별 소규모 스키마로 추출(결측은 null, 생성 금지).
- **Consistency(비LLM)**: 소스별 필드 비교. 숫자는 tolerance, dict는 키별 재귀, list-of-dict는 행/카운트 비교로 불일치 탐지.
- **Canonical(비LLM)**: 합의된 값 또는 다수결/우선순위로 채택해 최종 필드 집합 구성. 비어 있는 필드 최소화.
- **Tagging(LLM + 휴리스틱)**: 캐노니컬 필드/행에 허용된 6개 태그 중 선택. 실패 시 휴리스틱 보완.

## 파일 구조
- `configs/sections.yaml` : 캔 라벨 도메인용 섹션/필드 정의·힌트.
- `src/canonical_report/ingestion.py` : PPTX/XLSX/DOCX → `raw_blocks` 변환, XLSX 시트/표 JSON 병합.
- `src/canonical_report/structuring.py` : 태깅/추출 프롬프트 생성 및 파싱.
- `src/canonical_report/consistency.py` : 소스 간 필드 비교, diff 생성, 캐노니컬 합성.
- `src/canonical_report/reporting.py` : 텍스트 리포트, LLM 보고 프롬프트.
- `src/canonical_report/pipeline.py` : 전체 오케스트레이션.
- `src/canonical_report/api.py` : FastAPI 엔드포인트(`/extract`, `/consistency`, `/canonical`).
- `outputs/` : 실행 결과(`report_*.json`, `per-source/extracted_*.json`).
- `TODO.md` : 남은 과제.

## 설치
```bash
pip install -r requirements.txt
```
.env에 `OPENAI_API_KEY=...` 설정.

## 빠른 실행(클라이언트)
```bash
python main.py
```
- 기본 입력: `samples` 폴더의 PPTX/XLSX/DOCX 전부.
- 결과: `outputs/report_<timestamp>.json` (consistency, canonical, report_text, field_tags 포함).

## REST API
```bash
PYTHONPATH=./src uvicorn canonical_report.api:app --reload
```
Swagger: `http://localhost:8000/docs`

### /extract (POST)
- 입력: `{ "file_paths": [...], "schemas_path": "configs/sections.yaml" }`
  - `file_paths` 비우면 `samples` 폴더 자동 사용.
- 출력: `per_source_fields`, `per_source_provenance` (per-source 추출 결과).

### /consistency (POST)
- 입력: `/extract` 출력 JSON을 그대로 사용 (`per_source_fields`, `per_source_provenance`).
- 출력: `mapping`(LLM 필드 매핑), `consistency`(status, diffs).
  - diff는 실제 다른 부분만 표시(리스트-딕셔너리는 공통 행 제거 후 다른 키만 남김).

### /canonical (POST)
- 입력: `/extract` 출력 JSON.
- 출력: `mapping`, `consistency`, `canonical`, `field_tags`
  - `canonical.fields`: 가능한 한 모든 소스 값을 병합(매핑/공통 필드 모두 포함).
  - `field_tags`: LLM + 휴리스틱 태그({필드: [태그]} 또는 리스트-딕셔너리는 {식별자: [태그]}).

## Docker (FastAPI)
```bash
docker build -t canonical-report:local .
docker run -p 8000:8000 -e OPENAI_API_KEY=... canonical-report:local
```
- 기본 포트 8000, `GET /health` 헬스 체크 제공.

## 태그 정책
허용 태그는 6개로 고정:
- 일반 정보
- 영양·단위
- 알레르겐
- 첨가물·코드
- 표기·기한
- 원산지·공장

동작:
- 값이 없는 필드는 태깅 제외.
- 리스트-딕셔너리는 행 단위로 태깅(식별자 키를 LLM이 선택). 실패 시 휴리스틱 키워드로 추론.
- 응답에 허용 태그 외 값이 오면 필터링.

## 파이프라인 상세
1) **Ingestion**  
   - PPTX: 슬라이드/도형 텍스트·테이블  
   - XLSX: 시트 테이블 → 2컬럼은 dict, 그 외는 header+rows dict 리스트  
   - DOCX: 문단/표 텍스트  
   - 텍스트 블록 내 JSON 자동 파싱, XLSX 시트 원본 JSON 병합, provenance 유지.

2) **Structuring (LLM)**  
   - 태깅 프롬프트: 블록별 섹션 분류만 요청.  
   - 추출 프롬프트: 섹션 스키마 필드만 채우고 나머지는 null, 생성 금지.  
   - 리스트 응답은 value 래퍼 등 최소 보정.

3) **Consistency (비LLM)**  
   - 숫자: tolerance 비교.  
   - dict: 키별 재귀 비교.  
   - list-of-dict: 행 해시 멀티셋 비교, 공통 행 제거 후 다른 키만 남김.  
   - diff values는 실제 다른 부분만 포함.

4) **Mapping (LLM)**  
   - 소스별 필드명 → 스키마 canonical 필드로 그룹화.  
   - 동일 필드명 공통 비교도 병행.

5) **Canonical (비LLM)**  
   - 매핑/공통/원본 필드를 모두 합쳐 최대한 값 채움.  
   - 값이 달라도 우선순위/다수결로 best-effort 채택(필요 시 `resolution_policy = best_effort`).  
   - provenance는 매핑 기반 우선, 없으면 원본 키를 유지.

6) **Reporting**  
   - 텍스트 요약(`report_text`), LLM용 QA 프롬프트(`report_prompt`) 제공.

## 설정(Sections)
- `configs/sections.yaml`: 섹션/필드/힌트 정의. 새로운 필드 추가 시 스키마에만 추가하면 LLM 추출/매핑이 따라감.

## 샘플/산출물
- 입력: `samples/*.pptx|.xlsx|.docx`
- 출력: `outputs/report_<timestamp>.json`
  - `consistency`: 상태 + diffs(다른 부분만 표시)
  - `canonical`: 통합 값 + provenance + resolution_policy
  - `field_tags`: 허용 태그 기반 태깅 결과
  - `report_text`: 간단 리포트

## 주의/제한
- `python-pptx`, `openpyxl`, `python-docx` 등 종속성이 필요합니다. (`pip install -r requirements.txt`)
- LLM 오류/빈 응답 시 휴리스틱으로 보완하지만 100% 보장은 어려움.
- 리스트-딕셔너리 비교는 해시 기반이라 순서/여분 키에는 강인하지만 완전한 의미적 정렬은 아님.

## 개발 메모
- 정합성/캐노니컬은 모두 `consistency.py` 로직을 공유합니다.
- `field_tags`는 캐노니컬 값과 별도 최상위로 반환합니다(값은 `canonical.fields` 참조).
- diffs에는 실제로 다른 값/키/행만 남깁니다.
