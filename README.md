# 캔 라벨 변환 AI 파이프라인 가이드

PPTX/XLSX/DOCX 세 문서를 받아 원문(한국어 중심) 정보를 정합성 검증 후 하나의 캐노니컬 리포트로 합칩니다. 인제스트/정합성은 결정론적이며, LLM은 블록 태깅과 섹션별 추출에만 사용합니다. 결과는 `outputs/report_<timestamp>.yaml`로 저장됩니다.

## 폴더/모듈 구조
- `configs/sections.yaml` : 한국어 섹션/필드 정의와 힌트(캔 라벨 도메인용).
- `src/canonical_report/ingestion.py` : PPTX/XLSX/DOCX → `raw_blocks`(슬라이드/문단/셀 범위 등 provenance 포함).
- `src/canonical_report/structuring.py` : 태깅/추출 프롬프트 생성, LLM 응답 정규화, 리스트 응답 보정.
- `src/canonical_report/consistency.py` : 소스 간 값 비교, 불일치(diff) 기록, 캐노니컬 생성(단일 또는 합의 채택).
- `src/canonical_report/reporting.py` : 텍스트 리포트/QA 프롬프트 생성.
- `src/canonical_report/pipeline.py` : 전체 오케스트레이션(LLM 병렬 호출, 파생 필드 보강).
- `scripts/check_pptx_ingest.py` : `samples` 폴더의 PPTX/PPT 파싱 결과를 빠르게 확인.
- `outputs/` : 실행 시 생성되는 보고서 저장 위치.

## 설치 및 준비
1) Python 3.10+ 환경 준비  
2) 라이브러리 설치  
```bash
pip install -r requirements.txt
```
3) `.env` 파일에 API 키 설정  
```
OPENAI_API_KEY=your_key
```

## 실행 방법 (main.py 예시)
```bash
python main.py
```
- 기본 설정: `samples` 폴더 내 모든 PPT/PPTX/XLS/XLSM/XLSX/DOCX를 처리, `configs/sections.yaml` 스키마 사용, LLM은 gpt-4o-mini(JSON 응답), 수치는 기본 tolerance로 비교, 소스 우선순위 없음.
- 결과: `outputs/report_<timestamp>.yaml`에 `consistency`, `canonical`, `report_text` 저장.

## LLM 계약 (중요)
- 태깅 프롬프트 → JSON `{block_id, tags, confidence}`
- 추출 프롬프트 → JSON `{section, schema_version, data, source_id, provenance, extraction_notes}`
규칙: 스키마 필드만 채움, 없는 값은 null, 번역 금지(원문 언어 보존), JSON 포맷 엄수.

## 정합성/캐노니컬 정책
- `compare_records`: 수치형은 tolerance 내 일치, 비수치형은 동일/부분 일치 인정. 언어·순서 차이가 큰 필드(예: `원재료명_목록`, `제품명_국문`)는 diff 생략.
- `canonicalize`: 단일 소스 값도 채움, 다수 소스는 일치 시에만 채움(`single_or_consensus`). 불일치는 diff로 남음.
- 파생 로직: `배합표`/`원료규격_테이블`에서 원재료명을 모아 `원재료명_목록` 보강, 한글이 포함된 값으로 `제품명_국문` 보완.

## 섹션/필드(요약)
- 제품기본정보: 제품명_국문/영문, 코드, 브랜드, LOT, 제조/유통기한, 분류, 제조국가
- 원재료정보: 원재료명_목록, 알레르기, 원산지, 기준배치량, 배합표, 원료기능, 희석비율, 가공보조제여부
- 원료규격서: 원료규격_테이블(CAS, 중금속 등)
- 일반분석: 수분, 회분, 외관, pH, Brix, 일반시험
- 미생물: 총호기성생균수, 대장균군, 효모곰팡이
- 영양성분: 에너지(kJ/kcal), 단백질, 지방/포화지방, 탄수화물/당류, 나트륨, 식이섬유, 1회제공량, 추가영양성분
- 제품표기: 포장, 보관방법, 유통기한 표기, 내용량(값/단위/표기), 1회제공량(값/단위), 영양성분 표시기준

## 병렬 처리
- 태깅/추출 LLM 호출은 `ThreadPoolExecutor`로 병렬 실행하여 속도를 단축합니다. 네트워크/모델 속도에 따라 체감됩니다.

## 출력물
- `outputs/report_<timestamp>.yaml`
  - `consistency`: 정합성 상태와 diff 목록
  - `canonical`: 최종 값 + provenance(소스/블록)
  - `report_text`: 사람이 읽는 요약
- null 값은 저장/표시에서 숨겨집니다.

## 문제 해결 체크리스트
- 제품명/원재료가 비면: LLM 응답 JSON에 해당 필드가 있는지 확인, 프롬프트에 “국문/영문 분리, 번역 금지” 명시, 파생 로직이 `배합표`/`원료규격_테이블`을 포함하는지 확인.
- pptx가 안 보이면: `scripts/check_pptx_ingest.py`로 블록 확인 → 태깅 라벨/힌트에 pptx 키워드(원료규격서목록, CAS_NO 등) 추가.
- pH 등 값 불일치: 실제 값 차이(범위 vs 단일) 여부를 확인하고, 정책(우선순위/범위 허용)을 결정.
- 실행이 느리면: 불필요 블록 제거/병합, 동시성 조절, 샘플 파일 수 줄여 테스트.

## 커스터마이즈 방법
- 섹션/필드 추가·수정: `configs/sections.yaml`에서 필드와 `field_hints`를 추가하면 코드 수정 없이 적용.
- 정합성 정책 변경: `consistency.py`에서 필드별 예외 처리/부분 일치 규칙을 조정.
- 보고서 형식 변경: `reporting.py` 또는 `main.py`의 저장/출력 포맷 수정.

## 빠른 확인
- PPTX 파싱 확인: `python scripts/check_pptx_ingest.py`
- 전체 실행: `python main.py`

필요에 따라 스키마와 프롬프트를 도메인에 맞게 조정해 주세요. null 필드는 보고서에서 자동으로 숨겨집니다.
