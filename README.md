# Canonical Report Pipeline

**Canonical Report Pipeline**은 다양한 포맷(PPTX, XLSX, DOCX, PDF, TXT, CSV)의 문서에 흩어져 있는 제품 정보를 취합하여, **단일 정본(Canonical Record)**을 생성하고 데이터 간의 **정합성(Consistency)**을 검증하는 AI 기반 시스템입니다.

LLM은 맥락 파악이 필요한 "추출(Extraction)"과 "매핑(Mapping)"에 활용되며, 데이터의 비교, 병합, 보고서 생성과 같은 결정적 로직은 Python 코드로 엄격하게 제어하여 환각(Hallucination)을 최소화합니다.

---

## 1. 시스템 아키텍처 및 워크플로우

전체 파이프라인은 **ETL (Extract, Transform, Load)** 패턴을 따르며, 최종적으로 PDF 보고서와 구조화된 JSON을 산출합니다.

```mermaid
graph LR
    A[문서 업로드] --> B(Ingestion: 텍스트/표 추출)
    B --> C(Structuring: LLM 필드 추출)
    C --> D{Consistency: 데이터 비교}
    D --> E(Canonical: 정본 병합)
    E --> F[PDF 리포트 & JSON]
```

### 상세 단계
1.  **Ingestion (수집)**: 문서의 물리적 구조(문단, 표, 셀, 슬라이드)를 읽어 `Raw Block`으로 변환합니다. 각 블록에는 원본 위치(`source_id`, `provenance`)가 꼬리표처럼 붙습니다.
2.  **Structuring (구조화)**: LLM이 각 블록의 내용을 분석하여 미리 정의된 스키마(`configs/sections.yaml`)에 맞춰 키-값 쌍(Key-Value)으로 추출합니다.
3.  **Mapping (매핑)**: 서로 다른 문서에서 다르게 표현된 필드명(예: `제품명` vs `Product Name`)을 LLM을 이용해 동일한 의미로 연결합니다.
4.  **Consistency Check (정합성 검증)**: 매핑된 필드들의 값을 비교합니다. 단순 문자열 비교가 아닌, 단위 변환 및 노이즈 제거 후 실질적인 차이를 감지합니다.
5.  **Canonicalization (정본화)**: 충돌하는 데이터가 있을 경우 우선순위(Priority)나 다수결 등의 정책(`Resolution Policy`)에 따라 최종 값을 결정합니다.
6.  **Reporting (보고서)**: 최종 정본 데이터에 태그(일반 정보, 영양 등)를 부착하고, 검증 결과를 사람이 보기 편한 PDF로 생성합니다.

---

## 2. 모듈별 상세 기능 가이드

프로젝트의 핵심 로직은 `src/canonical_report/` 내부에 모듈화되어 있습니다.

| 모듈 파일 | 역할 및 주요 기능 |
| :--- | :--- |
| **`ingestion.py`** | **문서 파싱 엔진**. <br> - `python-docx`, `python-pptx`, `openpyxl`, `pdfplumber` 등을 사용하여 포맷별 텍스트/테이블을 추출합니다.<br> - 문맥 보존을 위해 문서의 계층 구조를 최대한 유지하며 데이터를 읽어들입니다. |
| **`structuring.py`** | **LLM 인터페이스**. <br> - Ingestion된 텍스트를 LLM에게 전달하여 JSON 형태로 구조화합니다.<br> - 스키마 기반 추출을 수행하여 불필요한 정보는 버리고 핵심 데이터만 남깁니다. |
| **`pipeline.py`** | **오케스트레이터**. <br> - 추출(`extract_per_file`), 정합성 체크(`check_consistency`), 정본 생성(`merge_canonical`) 등의 개별 함수들을 조합하여 전체 파이프라인을 실행합니다. |
| **`consistency.py`** | **비교 로직**. <br> - 값의 일치 여부를 판단합니다. <br> - List나 Dict 형태의 복잡한 데이터도 재귀적으로 비교하여 **실제 차이가 있는 부분(Diff)**만 발라냅니다. |
| **`reporting.py`** | **PDF 생성기**. <br> - `ReportLab`을 사용하여 시각적으로 깔끔한 PDF 리포트를 생성합니다.<br> - **Granular Tagging**: 복합 필드(예: 미생물) 내의 개별 항목(예: 세균수, 곰팡이)별로 각각 적절한 태그를 매핑하여 출력합니다. |
| **`api.py`** | **FastAPI 서버**. <br> - 외부 시스템과 통신하기 위한 REST API 엔드포인트를 제공합니다. |

---

## 3. API 워크플로우 (Integration Guide)

클라이언트는 보통 다음 3단계 순서로 API를 호출하여 작업을 수행합니다.

### Step 1: 데이터 추출 (`POST /extract`)
여러 문서를 업로드하여 LLM이 1차적으로 추출한 Raw 데이터를 확인합니다.
*   **Input**: 파일 목록 (`multipart/form-data`)
*   **Output**: 파일별 추출된 필드 데이터 (`per_source_fields`)

### Step 2: 정합성 사전 검증 (`POST /consistency`)
추출된 데이터 간에 어떤 충돌이 있는지 미리 확인합니다. (옵션 단계)
*   **Input**: Step 1의 결과 JSON
*   **Output**: 필드 매핑 결과 및 충돌 내역 (`diffs`)

### Step 3: 최종 정본 및 리포트 생성 (`POST /canonical`)
최종적으로 데이터를 병합하고 PDF 리포트를 생성합니다.
*   **Input**: Step 1의 결과 JSON (필요시 클라이언트가 데이터 수정 후 요청 가능)
*   **Output**:
    *   `canonical`: 병합된 최종 데이터
    *   `consistency`: 최종 정합성 상태
    *   `pdf_report`: 생성된 PDF 다운로드 링크 (S3 URI 또는 로컬 경로)
    *   `field_tags`: 각 필드/항목별 부착된 태그 정보 (예: `{"pH": ["영양·단위"]}`)

---

## 4. 설치 및 설정

### 필수 요구사항
*   Python 3.9+
*   OpenAI API Key

### 설치
```bash
# 가상환경 생성 및 활성화 (권장)
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# 패키지 설치
pip install -r requirements.txt
```

### 환경 변수 설정 (.env)
프로젝트 루트에 `.env` 파일을 생성하고 다음 변수를 설정하세요.
```ini
OPENAI_API_KEY=sk-proj-...
# (선택) PDF 리포트를 S3에 업로드하려면 설정
S3_REGION=ap-northeast-2
S3_BUCKET=my-bucket-name
S3_PREFIX=reports/
```

---

## 5. 실행 방법

### 로컬 개발 서버 실행
FastAPI 서버를 개발 모드로 실행합니다.
```bash
# Windows
set PYTHONPATH=src
uvicorn canonical_report.api:app --reload

# Mac/Linux
export PYTHONPATH=src
uvicorn canonical_report.api:app --reload
```
*   Swagger UI: `http://localhost:8000/docs`

### CLI 스크립트 실행 (테스트용)
서버 실행 없이 로컬 샘플 파일(`examples/input/`)을 사용하여 전체 파이프라인을 테스트합니다.
```bash
python run_local_report.py
```
결과는 `outputs/` 디렉토리에 저장됩니다.

### Docker 실행
```bash
# 이미지 빌드
docker build -t canonical-report:latest .

# 컨테이너 실행
docker run -p 8000:8000 --env-file .env canonical-report:latest
```

---

## 6. 태깅 시스템 (Tagging System)
보고서의 가독성을 위해 데이터는 다음 6가지 고정 태그 중 하나 이상으로 분류됩니다. 단순 필드뿐만 아니라 복잡한 테이블(Dict) 내부의 항목별로도 세밀하게 태깅됩니다.

*   `일반 정보` (General)
*   `영양·단위` (Nutrition/Unit)
*   `알레르겐` (Allergen)
*   `첨가물·코드` (Additive/Code)
*   `표기·기한` (Label/Dates)
*   `원산지·공장` (Origin/Factory)

---

## 7. 디렉터리 구조
```
D:\workspace\SKALA\canonical-report\
├── configs/              # 스키마 정의 (sections.yaml)
├── examples/             # 테스트용 입/출력 샘플 파일
├── fonts/                # PDF 리포트용 폰트 (NanumGothic)
├── src/
│   └── canonical_report/ # 핵심 소스 코드
│       ├── __init__.py   # 패키지 초기화
│       ├── api.py        # API 엔드포인트
│       ├── consistency.py# 데이터 일관성 검증 및 차이점 분석
│       ├── ingestion.py  # 다양한 문서 포맷에서 원시 데이터 추출
│       ├── models.py     # 데이터 모델 정의
│       ├── pipeline.py   # 전체 흐름 제어
│       ├── reporting.py  # PDF 생성 및 태깅 로직
│       └── structuring.py# LLM을 활용한 데이터 구조화 및 필드 추출
├── outputs/              # 결과물 저장소 (git ignore)
└── run_local_report.py   # 로컬 테스트 스크립트
```