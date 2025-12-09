# 캔 라벨 변환 AI 파이프라인 가이드

PPTX/XLSX/DOCX 세 문서를 받아 원문(한국어 중심) 정보를 정합성 검증 후 하나의 캐노니컬 리포트로 합칩니다. 인제스트·정합성은 결정론적이며, LLM은 블록 태깅과 섹션별 추출에만 사용합니다. 결과는 `outputs/report_<timestamp>.json`으로 저장됩니다.

## 주요 폴더/모듈
- `configs/sections.yaml` : 캔 라벨 도메인에 맞춘 한국어 섹션/필드 정의와 힌트.
- `src/canonical_report/ingestion.py` : PPTX/XLSX/DOCX → `raw_blocks` 변환(슬라이드/문단/셀 범위 등 provenance 포함).
- `src/canonical_report/structuring.py` : 태깅/추출 프롬프트 생성, LLM 응답 정규화(리스트 감싸기 등 최소 보정).
- `src/canonical_report/consistency.py` : 소스 간 값 비교, 불일치(diff) 기록, 캐노니컬 생성(단일 또는 합의 채택).
- `src/canonical_report/reporting.py` : 텍스트 리포트/QA 프롬프트 생성.
- `src/canonical_report/pipeline.py` : 전체 오케스트레이션(인제스트→LLM 추출→정합성→병합→보고).
- `outputs/` : 실행 시 생성되는 보고서/추출 저장 위치(`report_*.json`, `per-source/extracted_*.json`).
- `src/canonical_report/api.py` : FastAPI 엔드포인트(`/extract`, `/consistency`, `/canonical`) 제공, Swagger(`/docs`) 지원.

## 설치 및 준비
```bash
pip install -r requirements.txt
```
`.env` 파일에 `OPENAI_API_KEY=...` 설정.

## 실행 (예: main.py)
```bash
python main.py
```
- 기본: `samples` 폴더의 PPT/PPTX/XLS/XLSM/XLSX/DOCX 전체 처리, `configs/sections.yaml` 스키마 사용, LLM(gpt-4o-mini JSON) 호출 병렬 처리, 소스 우선순위 없음.
- 결과: `outputs/report_<timestamp>.json`에 `consistency`, `canonical`, `report_text` 저장.
- API: `uvicorn canonical_report.api:app --reload` 후 `/docs`에서 Swagger로 호출 가능
  - `/extract`: `file_paths`를 비우면 `samples` 폴더 자동 사용. 응답(`per_source_fields`, `per_source_provenance`)을 그대로 `/consistency`와 `/canonical` 입력에 붙여넣으면 됨.
  - `/consistency`: `/extract` 응답의 `per_source_fields`, `per_source_provenance`를 입력으로 정합성/매핑 결과 확인(프로비넌스는 비교에 사용하지 않음).
  - `/canonical`: `/extract` 응답의 `per_source_fields`, `per_source_provenance`를 입력하면 canonical 결과 반환(프로비넌스는 병합에는 사용하지 않음).

## API 상세 (Swagger `/docs` 참고)
### /extract (POST)
- 입력: `{"file_paths": [...], "schemas_path": "configs/sections.yaml"}`. `file_paths`가 비면 `samples` 폴더의 모든 지원 확장자를 자동 사용.
- 동작: 문서를 인제스트 → LLM 태깅/추출 → xlsx 시트·내장 JSON을 구조화 → per-source 결과 반환.
- 출력: `{"per_source_fields": {...}, "per_source_provenance": {...}}` (extracted_*.json과 동일).

### /consistency (POST)
- 입력: `/extract` 출력의 `per_source_fields`, `per_source_provenance` (동일 JSON을 붙여넣기), 옵션: `schemas_path`, `tolerance`, `priority`.
- 동작: LLM으로 필드명 매핑(캔 라벨을 해외 규정에 맞추는 맥락 안내) → 매핑된 필드 간 값 비교(숫자 중심) → diff/매핑/매핑된 필드 반환.
- 출력: `{"mapping": {...}, "consistency": {...}, "mapped_fields": {...}, "mapped_provenance": {...}}` (provenance는 비교에 사용하지 않음).

### /canonical (POST)
- 입력: `/extract` 출력의 `per_source_fields`, `per_source_provenance` (동일 JSON), 옵션: `schemas_path`, `tolerance`, `priority`.
- 동작: `/consistency`와 동일한 매핑/비교 수행 후, 일치하는 값으로 캐노니컬 병합.
- 출력: `{"mapping": {...}, "consistency": {...}, "canonical": {...}}`.

## LLM 입출력 계약
- 태깅 프롬프트 → JSON `{block_id, tags, confidence}`
- 추출 프롬프트 → JSON `{section, schema_version, data, source_id, provenance, extraction_notes}`
규칙: 스키마 필드만 채우고, 없는 값은 null, 번역 금지(원문 언어 보존), JSON 포맷 엄수.

## 정합성/캐노니컬 정책
- `compare_records`: 수치형은 tolerance 내 일치, 비수치형은 동일/부분 일치 인정. 구조/언어 차이가 큰 필드(예: `원재료명_목록`, `원료규격_테이블`)는 diff를 건너뜁니다.
- `canonicalize`: 단일 소스 값도 채우고, 다수 소스는 일치 시에만 채움(`single_or_consensus`). 불일치는 diff로 남습니다.
파생/보완 로직은 없습니다. LLM이 추출한 값과 문서 내 JSON 파싱 결과만 사용합니다.

## 섹션/필드 요약
- 제품기본정보: 제품명_국문/영문, 코드, 브랜드, 배치번호, 제조/유통기한, 분류, 제조국가
- 원재료정보: 원재료명_목록, 알레르기, 원산지, 기준배치량, 배합표, 원료기능, 희석비율, 가공보조제여부
- 원료규격서: 원료규격_테이블(CAS, 중금속 등)
- 일반분석: 수분, 회분, 외관, pH, pH_1퍼센트용액, Brix, 일반시험
- 미생물: 총호기성생균수, 대장균군, 효모곰팡이
- 영양성분: 에너지(kJ/kcal), 단백질, 지방/포화지방, 탄수화물/당류, 나트륨, 식이섬유, 1회제공량, 추가영양성분
- 제품표기: 포장, 보관방법, 유통기한 표기, 내용량(값/단위/표기), 1회제공량(값/단위), 영양성분 표시기준

## 병렬 처리
- 태깅/추출 LLM 호출을 `ThreadPoolExecutor`로 병렬 실행하여 속도를 단축합니다. 네트워크/모델 속도에 따라 체감됩니다.
- 정합성/병합 단계에서 필드명 매핑은 LLM이 담당합니다(목적: 캔 라벨 규격을 해외 규정에 맞게 정합/병합).

## 출력물
- `outputs/report_<timestamp>.json`
  - `consistency`: 정합성 상태와 diff 목록
  - `canonical`: 최종 값 + provenance(소스/블록)
  - `report_text`: 사람이 읽는 요약
  - null 값은 저장/표시에서 숨깁니다.

## 문제 해결 체크리스트
- 제품명/원재료 비면: LLM 응답에 해당 필드가 있는지 확인, 프롬프트에 “국문/영문 분리, 번역 금지” 명시, 파생 로직에 `배합표`/`원료규격_테이블` 포함 여부 확인.
- pptx 미반영: `scripts/check_pptx_ingest.py`로 블록 확인 → 태깅 라벨/힌트에 pptx 키워드(원료규격서목록, CAS_NO 등) 추가.
- pH 불일치: 시험 조건 차이(범위 vs 단일)인지 확인하고 정책(우선순위/범위 허용)을 결정.
- 느린 실행: 불필요 블록 제거/병합, 동시성 조절, 샘플 수를 줄여 테스트.

## 커스터마이즈
- 섹션/필드 추가·수정: `configs/sections.yaml`에서 필드와 `field_hints`를 변경하면 코드 수정 없이 적용.
- 정합성 규칙 변경: `consistency.py`에서 필드별 예외 처리/부분 일치 규칙 조정.
- 보고서 포맷 변경: `reporting.py` 또는 `main.py`의 출력/저장 포맷 수정.

## 빠른 확인
- PPTX 파싱 확인: `python scripts/check_pptx_ingest.py`
- 전체 실행: `python main.py`
