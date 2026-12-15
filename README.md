# parking-data

공영·무료 주차장 지도 앱이 내려받는 정적 JSON. 서버 없이 GitHub Actions 가 매월 5일 공공데이터포털 API 를 모아 `v1/` 을 갱신하고 GitHub Pages 로 내보낸다.

| 파일 | 내용 |
| --- | --- |
| `v1/version.json` | 스키마 번호·데이터 버전(`YYYYMMDDNN`)·건수·sha256 |
| `v1/parking.json` | 전국 주차장(`cols`/`rows` 열 배열) |
| `v1/ev.json` | 전기차 충전소(충전소 단위로 묶음) |
| `v1/ev_limit.json` | 충전소 이용 제한(`limitYn`·`limitDetail`) — 제한이거나 사유가 있는 곳만 |
| `status.json` | 마지막 실행 시각·결과(앱은 읽지 않음) |
| `overrides.json` | 오류 제보로 확인한 정정값·숨길 ID |

## 출처
- 공공데이터포털 「전국주차장정보표준데이터」 (국토교통부, 지방자치단체)
- 한국환경공단 「전기자동차 충전소 정보」 — 공공누리 제1유형(출처 표시)

공공데이터 기준이라 실제 요금·운영시간과 다를 수 있다.

## 로컬 실행
```bash
python3 -m venv .venv && .venv/bin/pip install pytest && .venv/bin/pytest -q
DATA_GO_KR_KEY=... python3 scripts/build_data.py           # API (키는 환경변수로만)
python3 scripts/build_data.py --from-csv 표준데이터.csv      # API 없이 주차장만
```
- 인증키는 GitHub Secrets `DATA_GO_KR_KEY` 에만 둔다. 파일·로그·커밋에 넣지 않는다.
- 검증(건수 15,000 미만·이전 대비 90% 미만·ID 중복·필수 필드 누락)에 걸리면 데이터 파일은 그대로 두고 `status.json` 만 남긴 채 실패한다.
- 앱 ID = `주차장관리번호@제공기관코드`(원천 관리번호가 기관끼리 겹친다). 그래도 겹치면 `#` + 이름·좌표 해시 6자리.
