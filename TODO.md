## TODO: 원료규격 테이블 불일치 감지 개선

- 현상: `mapping`에 `원료규격_테이블`이 포함되어도 a.docx vs lemon_ingredients.pptx의 행별 값 차이(GMO 여부, 수분 퍼센트 등)가 `consistency.diffs`에 잡히지 않는 경우가 있음.
- 의도: 매핑된 리스트-딕셔너리 필드는 모든 하위 값까지 비교하여 하나라도 다르면 `diffs`에 `field: 원료규격_테이블` 항목이 추가되어야 함.
- 현재 시도:
  - `consistency.py`는 dict 재귀 비교, list-of-dict 해시 멀티셋 비교로 구현되어 있음.
  - `api.py`에서 `mapping`에 기반한 별도 레코드(`_build_mapping_records`)를 만들어 추가 비교 후 병합함.
- 남은 이슈 가설:
  - `apply_field_mapping` 또는 LLM 매핑 결과가 `원료규격_테이블`을 canonical 키로 채우지 못했을 가능성.
  - `mapping`이 잘 생성돼도 `check_consistency` 입력에 값이 비어 있는 케이스가 있을 수 있음(매핑 경로 불일치 등).
- 다음 단계 아이디어:
  - `api.py`에서 `mapping_filtered`를 기준으로 `mapping_records`를 로그/디버깅 출력하여 실제 비교에 들어가는 값 확인.
  - `check_consistency` 호출 전에 `mapping_records`가 `원료규격_테이블` 키로 두 소스(a.docx, lemon_ingredients.pptx) 리스트-딕셔너리를 포함하는지 검증하는 어설션/로그 추가.
  - 필요 시 `mapping`을 우회하여 `per_source_fields`의 동일 필드명(`원료규격서목록`)을 직접 비교하는 백업 경로를 추가.
  - `_diff_only`에서 리스트-딕셔너리 공통행 제거 로직을 보완해, 실제 다른 필드만 남기도록 추가 구현 필요.
