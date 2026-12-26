# parking-data — 이 레포에서 일하기 전에

무료주차 지도 앱(`apps/parking-map`)이 내려받는 정적 JSON 을 만드는 **공개** 저장소. GitHub Actions 가 매월 5일 공공데이터포털 API 로 수집해 `v1/` 을 갱신하고 GitHub Pages(`https://tjdrhs90.github.io/parking-data/`)로 내보낸다.

공통 규칙은 `/Users/ssg/projects/CLAUDE.md`. 데이터 계약(스키마·ID·버전·검증)의 정본은 앱 레포 `docs/LLD.md` 다. 여기서 바꾸면 앱 코덱(`lib/data/data_codec.dart`)과 같이 바꾼다.

## 지킬 것
- **공개 저장소다.** 인증키는 GitHub Secrets `DATA_GO_KR_KEY` 에만 둔다. 파일·로그·커밋에 넣지 않고, 로그에 요청 URL 을 찍지 않는다.
- 일일 한도: 주차장 10,000회, 충전소 개발계정 1,000회(전 사용자 합계). 수동 실행을 반복하지 않는다.
- 원천 오타 필드(`weekdayOperColseHhmm`, `holidayCloseOpenHhmm`)는 고치지 말고 그대로 읽는다. 표준데이터 CSV 는 cp949.
- 앱 ID = `주차장관리번호@제공기관코드`(+충돌 시 `#해시6`). 한 번 정한 규칙을 바꾸면 사용자 즐겨찾기가 끊긴다.
- `ev.json`·`parking.json` 에 열을 덧붙이거나 순서를 바꾸지 않는다. 1.0.0 앱은 열이 상수와 정확히 같아야 읽고, 다르면 갱신을 통째로 버린다. 새 정보는 `ev_limit.json` 처럼 별도 파일 + `version.json` 새 키로 낸다(앱 `docs/LLD.md` §1-3).
- 주소와 좌표가 다른 지역을 가리키는 곳은 `drop_misplaced` 가 뺀다(2026-12 자료에서 246곳). 거리만으로 거르면 백령도·성산읍 같은 곳이 빠지니 이웃 시설을 같이 보는 조건을 없애지 않는다. 빠진 곳의 바른 좌표를 알면 `overrides.json` 에 넣는다.
- `v1/version.json` 은 항상 마지막에 쓴다. 검증에 걸리면 데이터는 그대로 두고 `status.json` 만 남긴다.
- 테스트: `.venv/bin/pytest -q` (fixtures 는 `tests/fixtures/`).
