# 인천공항 T1 발렛파킹(maxerve) 빈자리 감시 — 설계

## 목적

인천공항 제1여객터미널 공식 주차대행(maxerve) 예약 사이트에서 특정 입차일의 **일반 주차대행** 자리가 만차에서 풀리면 ntfy로 알린다. 예약은 사람이 폰으로 직접 한다. 현재 12/24·12/31 두 날짜가 모두 만차(700/700)라 취소분을 잡으려는 것이다.

## 목표

- 기존 네이버·야놀자와 같은 방식으로 세 번째 제공자(maxerve)를 추가한다.
- 입차일별 잔여석 = 정원 − 예약 건수. 잔여가 생기면 `예약 가능` 알림, 잔여가 늘면 재알림(기존 규칙 그대로).
- 조회 간격 평균 1분.

## 비목표

- 자동 예약·양식 입력·휴대폰 인증 요청(프로젝트 원칙: 알림만).
- 프리미엄 주차대행(`v_type=P`). 일반(`D`)만 본다.
- 사이트의 "예약 마감" 날짜 구간(`new Date('2026-07-22')` 같은 하드코딩 블록) 해석. 지금 대상 날짜와 무관하다.

## 반(反)목표

- **조회 실패를 매진이나 잔여석으로 바꾸는 것.** 사이트 JS는 응답이 숫자가 아니면 `parseInt(...) || 0`으로 0건(=빈자리)으로 읽는다. 그대로 따라 하면 오류 페이지가 "700석 잔여" 알림이 된다.
- **개인정보를 저장소에 남기는 것.** 공개 저장소다. 전화번호·차량번호·편명·차종은 설정·상태·로그·문서 어디에도 넣지 않는다.

## 사이트 동작(2026-12-14 확인)

- 예약 페이지: `GET https://maxerve-mparking.com/reserve/` (HTML, 쿠키 불필요)
- 예약 건수: `POST https://maxerve-mparking.com/reserve/usedate_check.aspx`, form `u_date=YYYY-MM-DD&v_type=D` → 본문이 정수 하나(예: `700`). 12/24 조회 결과 `700`.
- 정원은 페이지 JS에 있다.
  ```js
  var cnt = 700;
  if (post_use_date >= "2027-01-01" && post_use_date <= "2027-02-28") {
      cnt = 300;
  }
  ```
  사이트는 `count >= cnt`이면 만차 팝업을 띄운다.
- 날짜 선택은 오늘(당일 포함)부터 가능하다. 당일은 현재 시각 이후 시간만 고를 수 있다.

## 접근 방식

| 안 | 내용 | 장단점 |
|---|---|---|
| A | 정원을 코드 상수로(700, 2027-01~02는 300) | 단순, 요청 1회. 사이트가 정원을 바꾸면(증설) 빈자리를 놓친다 |
| **B (선택)** | 매 조회마다 예약 페이지를 받아 정원 규칙을 파싱 | 사이트가 실제 적용하는 정원을 따른다. 파싱 실패는 `malformed_response`로 `unknown` 처리. 대가로 조회당 약 60KB GET 1회 추가 |

사용자가 B를 골랐다. 놓치면 안 되는 쪽이 "자리가 생겼는데 알림이 안 오는 경우"이기 때문이다.

## 결정된 것

- 알림만 한다(사용자 결정).
- 정원은 매 조회 페이지에서 읽는다(사용자 결정, 안 B).
- **설정 형태**: 제공자는 기존처럼 URL 호스트로 구분한다. maxerve 모니터는 네이버와 같은 모양의 `targets`(`date`·`times`)를 쓴다. `times`는 입차 시각 하나이고 필수다.
  ```json
  {
    "id": "icn-t1-valet-20261224",
    "name": "인천공항 T1 발렛 (12/24 입차)",
    "enabled": true,
    "url": "https://maxerve-mparking.com/reserve/",
    "targets": [{ "date": "2026-12-24", "times": ["17:00"] }]
  }
  ```
  `monitors.json`에는 두 건(12/24 17:00, 12/31 10:00)을 각각 모니터로 넣는다.
- **감시 끝(사용자 결정, 2026-12-14)**: 감시 대상에는 항상 끝이 있어야 하고, 지난 대상은 감시하지 않는다. 끝은 날짜 + 시각이다. 예약할 대상이 되는 시각은 필수이고, 시각이 원래 없는 끝(날짜만 쓴 `expires_at`, 야놀자 판매 종료일)은 그날 23:59로 자동으로 채운다. 세 제공자에 똑같이 적용한다.
  - 네이버: 각 회차 시각. 시각이 곧 예약할 회차라 필수다.
  - maxerve: 입차 시각. 감시 목적은 예약이고 예약 대상이 입차 시각이므로 네이버와 똑같이 필수다(사용자 결정). 그 시각에 대상에서 빠진다. 입차 당일도 입차 시각 전까지는 남는다(사이트가 당일 예약을 받는다).
  - 야놀자: 옵션별 판매 종료일 23:59. 상품 페이지 `saleEndDate`(날짜만)를 매 조회 때 읽어 상태 파일(`sale_end_date`)에 남긴다. `has-active-targets`는 네트워크 없이 이 값으로 판단한다. 첫 조회 전에는 모르므로 감시하고 첫 조회에서 채운다. 종료일을 못 읽으면 `malformed_response`다.
  - `expires_at`은 세 제공자 모두 선택이며 더 일찍 끊을 때 쓴다. 날짜만(`YYYY-MM-DD`) 쓰면 그날 23:59 KST다.
  - 변경 이력: 처음에는 `dates` 배열 + 필수 `expires_at`(입차 시각)으로 만들었다. 네이버와 같은 방식이 맞다는 지적으로 `targets` + `time`으로 바꿨다. 이어 세 제공자의 일관성 지적으로 키를 `times`로 맞추고, 야놀자 `expires_at` 필수를 판매 종료일 자동 세팅으로 바꿨다. 마지막으로 maxerve 입차 시각 생략(23:59)을 없애고 네이버처럼 필수로 했다.
- **조회 간격**: `DEFAULT_INTERVAL_SEC` 70 → 50, 지터 20 유지 → 50~70초(평균 1분). 전역값이라 네이버·야놀자도 함께 바뀐다(현재 다른 활성 감시 없음). README와 `OUTAGE_ALERT_ITERATIONS` 주석의 "약 6~8분"도 고친다(약 4~6분).
- **알림 문구**: 제목 `[모니터명] 예약 가능 — 2026-12-24 일반 주차대행`, 본문에 `잔여 수량: N`, 클릭 시 예약 페이지.

## 빌더에게 맡기는 것(설계자가 정한 기본값)

- 새 모듈 `src/booking_slot_watch/maxerve.py`: `yanolja.py`처럼 `RetryingClient` 상속 클라이언트 + 순수 파싱 함수.
  - `parse_capacity_rule(html)`: 기본 `var cnt = N;`은 **정확히 1개**여야 한다(아니면 `malformed_response`). `if (post_use_date >= "A" && post_use_date <= "B") { cnt = N; }` 블록은 0개 이상.
  - `capacity_for(rule, date)`: 구간에 들면 그 값, 아니면 기본값.
  - `parse_booked_count(text)`: 공백 제거 후 `^\d+$`가 아니면 `malformed_response`.
  - 잔여 = `max(정원 − 건수, 0)`.
- 묶음 조회: 같은 사이트의 모든 maxerve 날짜를 하나의 요청 묶음으로 처리한다. 페이지 GET 1회 → 날짜마다 POST 1회. 페이지 실패는 묶음 전체 실패, 날짜 POST 실패는 그 날짜만 실패.
- 모델: 식별자 `MaxerveValet`(필드 없는 frozen dataclass), 요청 묶음 `ValetRequest`. 입차일·입차 시각은 기존 `MonitorConfig.targets`(`SlotTarget(date, (time,))`)에 담는다. `FetchRequest`·`Clients`·`_fingerprint`(`maxerve/reserve`)에 추가.
- 상태 키: `{id}:valet:{YYYY-MM-DD}` (`state.py`에 `valet_key`).
- 설정 검증: maxerve 모니터에 `variants` 금지, `targets` 항목은 `date`·`times`(네이버와 같은 키), `times`는 하나만. 활성 모니터는 입차일 1개 이상. 입차일 중복 금지. URL 경로는 `/reserve/` 또는 `/reserve`만 허용.
- 테스트: `tests/test_maxerve.py`(파싱 순수 함수, 실제 페이지에서 잘라낸 fixture), `test_config.py`·`test_monitor.py`에 maxerve 경우 추가. 기존 테스트 패턴을 따른다.
- 문서: README(지원 범위·동작 방식·설정 예·문제 해결·주의), `docs/CONFIG_AND_STATE.md`, `monitors.example.json`.

## 제약

- 공개 저장소. 개인정보 금지(위 반목표).
- 모든 실행은 `uv run`. `ruff`·`mypy`·`pytest` 통과.
- `pyproject.toml`·워크플로는 바꾸지 않는다(새 의존성 없음).

## 확인되지 않은 위험

- GitHub Actions IP에서 maxerve가 차단되는지 모른다. 실제로 돌려 봐야 안다. 차단되면 `rate_limited`/`http_error`가 이어지고 `감시 실패` 알림이 온다.
- 페이지 JS 형식이 바뀌면 정원 파싱이 실패한다. 이때는 `unknown`으로 두고 오류 알림이 간다(조용히 틀리지 않는다).
- 덕수궁 감시가 끝나 `monitor.yml` 워크플로가 꺼져 있을 수 있다. 배포 전에 `gh workflow list`로 확인하고 필요하면 켠다.
