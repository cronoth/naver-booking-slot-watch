# naver-booking-slot-watch

네이버 예약 상품의 **특정 날짜·특정 시간 회차** 잔여석을 감시하고, 매진이 풀리면 [`ntfy`](https://ntfy.sh)로 폰에 알림을 보낸다. 야놀자 레저 상품은 **옵션(variant)별 판매 상태**(품절 → 판매 중)를, 인천공항 제1여객터미널 공식 주차대행(maxerve)은 **입차일별 일반 주차대행 잔여석**을 같은 방식으로 감시한다.

```
[8월 29일 예약] 예약 가능 — 2026-08-29 14:30
잔여 수량: 1
이전 상태: 매진
확인 시각: 2026-07-28 14:30:12 KST
```

## 지원하는 것

- 여러 예약 URL, URL마다 여러 날짜, 날짜마다 여러 시간 회차
- 회차별 잔여 수량 확인과 회차별 독립 상태 관리
- 야놀자 레저 상품의 옵션별 판매 상태(`SOLD_OUT` → `IN_SALE`) 감시. 수량은 보지 않는다
- 인천공항 T1 발렛(maxerve)의 입차일별 일반 주차대행 잔여석(정원 − 예약 건수) 감시
- `매진 → 예약 가능` 전환 알림
- 예약 가능 상태에서 잔여 수량이 늘 때 재알림(선택)
- 중복 알림 방지
- 만료 시각이 지나면 자동 중단
- 일일 Heartbeat로 살아 있음 확인
- GitHub Actions에서 5시간 30분 단위 연결 실행

## 하지 않는 것

- **자동 예약을 하지 않는다.** 알림만 보낸다.
- 네이버 로그인·쿠키·CAPTCHA를 다루지 않는다.
- maxerve 예약 양식 입력·휴대폰 인증 요청을 하지 않는다. 프리미엄 주차대행은 감시하지 않는다.
- Playwright로 페이지를 렌더링하지 않는다. 네이버는 GraphQL API를 직접 호출하고, 야놀자는 상품 페이지 HTML에 들어 있는 `__NEXT_DATA__` JSON을, maxerve는 예약 페이지 JS의 정원과 `usedate_check.aspx`의 예약 건수를 읽는다.

## 동작 방식

```
monitors.json ─┬─ 네이버: 상품+날짜로 묶어 GraphQL hourlySchedule 1회 호출
               │     └─ 응답에서 회차별 unitStock - unitBookingCount 계산
               ├─ 야놀자: 상품으로 묶어 상품 페이지 HTML 1회 조회
               │     └─ __NEXT_DATA__의 variantStatusCode가 IN_SALE이면 1, 아니면 0
               ├─ maxerve: 예약 페이지 1회 조회(정원 규칙) + 입차일마다 예약 건수 1회
               │     └─ 잔여 = max(정원 - 건수, 0)
               └─ 대상마다
                     ├─ 잔여 >= 기준 → available → 이전 상태와 비교해 알림 판단
                     ├─ 잔여 <  기준 → sold_out
                     └─ 오류·응답 구조 변경·대상 없음 → unknown (이전 상태 보존)
                          ↓
                  state/availability.json (대상별 키, 원자적 저장)
```

야놀자 페이지의 `quantityPerPerson` 같은 숫자는 구매 수량 선택 상한이지 재고가 아니다(품절 옵션에도 숫자가 남아 있다). 그래서 상태 코드만 본다.

maxerve 정원은 예약 페이지 JS(`var cnt = 700;`과 기간별 `cnt = 300;`)에서 조회할 때마다 읽는다. 사이트가 정원을 바꾸면 그대로 따라간다. 사이트 JS는 건수 응답이 숫자가 아니면 0건(=빈자리)으로 읽지만, 여기서는 조회 실패(`malformed_response`)로 다룬다.

**조회 실패를 매진으로 취급하지 않는다.** API 오류와 `0석`은 다른 사건이므로 `unknown`으로 두고 직전 정상 상태를 유지한다. 이게 이 도구의 핵심 계약이다.

## 빠른 시작

[`uv`](https://docs.astral.sh/uv/)만 설치하면 된다. 인터프리터와 가상환경은 `uv`가 `.python-version`과 `pyproject.toml`을 보고 맞춘다.

```powershell
uv run --extra dev ruff check .
uv run --extra dev mypy
uv run --extra dev pytest
uv run booking-slot-watch --help
```

**모든 실행은 `uv run`을 쓴다.** 시스템 `python`을 직접 호출하지 않는다. 파이썬 버전의 단일 출처는 `.python-version`과 `pyproject.toml`의 `requires-python`이며, 문서에는 버전을 적지 않는다.

## 감시 대상 설정

[`monitors.json`](monitors.json)이 실제 감시 설정이다. 코드를 고치지 않고 이 파일만 바꿔서 대상을 추가·변경·중단한다. GitHub 웹 편집기로 수정해도 된다.

```json
{
  "version": 1,
  "defaults": {
    "notify_when_remaining_at_least": 1,
    "notify_on_initial_available": true,
    "notify_on_increase": true,
    "error_alert_threshold": 3
  },
  "monitors": [
    {
      "id": "event-20260829",
      "name": "8월 29일 예약",
      "enabled": true,
      "url": "https://m.booking.naver.com/booking/12/bizes/472710/items/7804183",
      "targets": [{ "date": "2026-08-29", "times": ["10:30", "12:30", "14:30"] }],
      "expires_at": "2026-08-29T17:00:00+09:00"
    }
  ]
}
```

야놀자 레저 상품은 `targets` 대신 `variants`(옵션 variantId 배열)를 쓴다. 제공자는 URL 호스트로 구분하므로 별도 필드가 없다.

```json
{
  "id": "vivaldi-premium-2627",
  "name": "비발디 26/27 프리미엄 시즌패스",
  "enabled": true,
  "url": "https://leisure-web.yanolja.com/leisure/10374449",
  "variants": [15375322, 15375323]
}
```

인천공항 T1 발렛(maxerve)은 네이버와 같은 모양의 `targets`에 입차일(`date`)과 입차 시각(`times`, 하나)을 쓴다. 일반 주차대행만 본다. 전화번호·차량번호·편명은 감시에 필요 없으므로 넣지 않는다(공개 저장소다).

```json
{
  "id": "icn-t1-valet-20261224",
  "name": "인천공항 T1 발렛 (12/24 입차)",
  "enabled": true,
  "url": "https://maxerve-mparking.com/reserve/",
  "targets": [{ "date": "2026-12-24", "times": ["17:00"] }]
}
```

지켜야 할 것:

- `id`는 저장소 전체에서 유일해야 한다. 상태 키가 네이버는 `{id}:{date}:{time}`, 야놀자는 `{id}:variant:{variantId}`, maxerve는 `{id}:valet:{date}`다.
- 감시 대상에는 항상 끝이 있다. 끝은 날짜에 시각을 붙여 정한다.
  - 네이버: 각 회차 시각. 시각이 곧 예약할 회차라 `times`는 필수다.
  - maxerve: 입차 시각. 네이버와 같은 이유로 `times`(하나)는 필수다.
  - 야놀자: 옵션별 판매 종료일. 상품 페이지(`saleEndDate`)에서 조회 때 읽어 상태 파일에 남긴다. 날짜만 있으므로 그날 23:59에 끝난다. 첫 조회 전에는 종료일을 모르므로 감시하고, 첫 조회에서 채운다.
- `expires_at`은 세 제공자 모두 선택이며 위 끝보다 일찍 끊을 때 쓴다. timezone offset을 넣은 시각(`2026-11-08T18:00:00+09:00`)이나 날짜만(`2026-11-08` → 그날 23:59 KST) 쓴다. offset 없는 시각은 설정 오류다.
- `times`는 `HH:MM` 배열이다. `9:00`이나 `09:00:00`은 거부된다.
- 야놀자 모니터에는 `targets`를, 네이버·maxerve 모니터에는 `variants`를 쓸 수 없다. 야놀자 모니터의 `notify_when_remaining_at_least`는 `1`만 허용한다(판매 상태만 보므로 잔여는 0 또는 1이다).
- maxerve 입차 시각은 하나만 쓴다. 입차 당일도 입차 시각 전까지 감시하고(사이트가 당일 예약을 받는다), 입차 시각이 되면 빠진다. 입차 건마다 모니터를 하나씩 둔다.
- 중단은 `"enabled": false` 또는 `expires_at`을 과거로 두면 된다.
- 같은 URL·같은 날짜의 여러 시간은 GraphQL 호출 한 번으로, 같은 야놀자 상품의 여러 옵션은 페이지 조회 한 번으로 묶인다. maxerve는 예약 페이지를 한 번 읽고, 같은 입차일은 여러 모니터가 감시해도 건수를 한 번만 조회한다. 입차일마다 건수를 받는 즉시 판정·알림하므로, 뒤 입차일 조회가 늦어져도 앞 입차일 알림은 기다리지 않는다.

형식 예시는 [`monitors.example.json`](monitors.example.json), 전체 필드 정의는 [`docs/CONFIG_AND_STATE.md`](docs/CONFIG_AND_STATE.md)에 있다.

### 대상 시간을 정확히 알아내기

**추측하면 안 된다.** 판매자가 회차 시각을 바꾸거나 상품을 갈아끼우면 존재하지 않는 시간을 감시하게 되고, 그 회차는 영구히 `unknown`이 되어 알림이 오지 않는다.

`check-once`를 한 번 돌려 로그를 확인한다. 지정한 시간이 응답에 없으면 `error=slot_not_found`가 찍힌다.

```powershell
$env:NTFY_TOPIC = "본인-토픽"
uv run booking-slot-watch check-once
```

### 야놀자 variantId 알아내기

옵션 ID는 화면에 보이지 않는다. 상품 URL을 주면 옵션 ID·상태·이름을 출력한다. ntfy 설정은 필요 없다.

```powershell
uv run booking-slot-watch list-variants --url https://leisure-web.yanolja.com/leisure/10374449
```

```text
product=10374449 status=IN_SALE
variantId	status	group / name
15375318	IN_SALE	스마트 / 리프트 시즌패스(1인) + V300락커(1~2인용)+스마트혜택
15375322	SOLD_OUT	프리미엄 / 리프트 시즌패스(1인) + V300락커(1~2인용)+프리미엄혜택
```

## ntfy 앱 설정

1. [ntfy 앱](https://ntfy.sh/app)을 설치한다(Android / iOS / 웹).
2. 추측하기 어려운 무작위 토픽 이름을 정한다. **ntfy.sh는 공개 서버이므로 토픽 이름 자체가 비밀이다.** 이름을 아는 사람은 누구나 알림을 읽고 보낼 수 있다.
3. 앱에서 `+` → 토픽 이름 입력 → `Subscribe`. 서버는 기본값(`ntfy.sh`) 그대로 둔다.
4. 전송이 되는지 확인한다.

```powershell
$env:NTFY_TOPIC = "본인-토픽"
uv run booking-slot-watch send-test-notification
```

자체 ntfy 서버를 쓰면 `NTFY_SERVER_URL`을, 인증이 필요하면 `NTFY_TOKEN`을 설정한다. Heartbeat를 별도 토픽으로 받으려면 `NTFY_HEARTBEAT_TOPIC`을 설정한다(없으면 일반 토픽으로 간다).

## CLI

| 명령 | 설명 | ntfy 필요 |
|---|---|:---:|
| `validate-config` | `monitors.json` 검증 | |
| `has-active-targets` | 활성 대상 존재 여부를 exit code로 반환 | |
| `check-once` | 활성 대상을 한 번 조회하고 필요하면 알림 | O |
| `monitor` | 장시간 반복 감시 루프 | O |
| `send-test-notification` | ntfy 테스트 알림 전송 | O |
| `send-ops-alert` | 운영 경고를 ntfy로 전송(`--message`). 워크플로 셸이 사용 | O |
| `list-variants` | 야놀자 상품 URL(`--url`)의 옵션 ID·상태·이름 출력 | |

공통 옵션: `--config`(기본 `monitors.json`), `--state`(기본 `state/availability.json`)

exit code:

| 코드 | 의미 |
|---:|---|
| `0` | 성공 |
| `1` | 실행 오류 |
| `2` | 설정 오류 |
| `3` | 활성 대상 없음 |
| `4` | 모든 조회 실패 |

### 환경변수

| 변수 | 기본값 | 설명 |
|---|---:|---|
| `NTFY_TOPIC` | 없음(필수) | 알림 토픽 |
| `NTFY_SERVER_URL` | `https://ntfy.sh` | ntfy 서버 |
| `NTFY_TOKEN` | 없음 | Bearer 토큰 |
| `NTFY_HEARTBEAT_TOPIC` | `NTFY_TOPIC` | Heartbeat 전용 토픽 |
| `CHECK_INTERVAL_SEC` | `50` | 조회 간격. `30` 미만은 거부한다 |
| `CHECK_JITTER_SEC` | `20` | 간격에 더할 무작위 지터 |
| — | — | 이 세 값의 기본값은 `monitor.py`가 유일한 출처다. 워크플로는 다시 적지 않는다 |
| `LOOP_MINUTES` | `330` | 한 프로세스가 사는 시간(분). 5시간 30분. `10`~`350` 범위만 허용 |

## GitHub Actions 운영

한 job이 약 5시간 30분 살아 있으면서 50~70초(평균 1분)마다 조회하고, 끝날 때 활성 대상이 남아 있으면 다음 실행을 트리거한다. 체인이 끊기면 5시간 cron이 복구한다. 모든 대상이 만료·비활성이면 연결 실행을 만들지 않고 멈춘다.

### Secret 등록

```powershell
gh secret set NTFY_TOPIC --body "본인-토픽"
gh secret list
```

선택 항목:

```powershell
gh secret set NTFY_SERVER_URL --body "https://ntfy.example.com"
gh secret set NTFY_TOKEN --body "tk_..."
gh secret set NTFY_HEARTBEAT_TOPIC --body "별도-토픽"
```

### 최초 실행과 로그

```powershell
gh workflow list
gh workflow run monitor.yml
gh run list --workflow monitor.yml --limit 5
gh run watch
gh run view <RUN_ID> --log
```

### 감시 대상 변경·중단

`monitors.json`을 고쳐서 push하면 실행 중인 job이 취소되고 새 설정으로 즉시 다시 시작한다(`concurrency` + `cancel-in-progress`).

```powershell
git add monitors.json
git commit -m "config: update booking targets"
git push
```

상태 파일 커밋은 `push` 트리거 대상이 아니다(`state/**`가 `paths`에 없음). 그래서 상태 커밋이 워크플로를 다시 켜는 무한 루프가 생기지 않는다.

중단은 `"enabled": false` 또는 `expires_at`을 과거로 두면 된다. 지난 회차는 자동으로 제외된다 — 지난 날짜뿐 아니라 오늘 이미 시작된 시각도 빠지므로, 대상이 전부 지나간 모니터는 그것만으로 비활성이 된다. 유예 시간은 없다(시작 시각과 같으면 이미 지난 것으로 다룬다).

감시가 완전히 끝났으면 복구용 cron이 5시간마다 빈 job을 띄우지 않도록 워크플로를 끈다.

```powershell
gh workflow disable monitor.yml
```

### `concurrency` 동작

`push`만 실행 중인 job을 즉시 취소하고 새 설정으로 다시 시작한다. `schedule`과 `workflow_dispatch`는 취소하지 않고 큐에서 기다린다.

- `schedule`: cron 주기(5시간)가 루프 길이(5시간 30분)보다 짧아서, 취소하게 두면 복구용 cron이 매번 살아 있는 job을 죽여 자기 연결 실행이 영원히 일어나지 않는다.
- `workflow_dispatch`: 연결 실행이 스스로 dispatch하는 순간 마무리 중인 부모 job이 취소돼, 정상 인계가 모두 이력에 `cancelled`로 남는다. 그러면 진짜 취소와 정상 인계를 구분할 수 없다.

따라서 이력의 `cancelled`는 "설정을 push해서 새 설정으로 재시작했다"는 뜻으로만 읽으면 된다.

### exit code와 워크플로의 관계

`monitor`가 `3`(활성 대상 없음)으로 끝나면 job은 성공으로 처리하되 다음 실행을 만들지 않는다. `1`·`2`로 끝나면 job이 실패해 연결이 끊기고, 5시간 cron이 복구한다. 루프는 조회 실패로 종료하지 않으므로 `4`를 반환하지 않는다.

## 프로젝트 구조

```text
.github/workflows/
  monitor.yml            5시간 30분 감시 job, 상태 커밋, 다음 실행 연결, cron 복구
  test.yml               ruff / mypy / pytest
src/booking_slot_watch/
  __main__.py            CLI 진입점과 exit code
  models.py              설정 자료형 (frozen dataclass)
  config.py              monitors.json 로딩·검증, URL 파싱(제공자 구분), 요청 그룹화
  http_client.py         재시도·백오프·Session 교체 공통 베이스와 FetchError
  naver.py               hourlySchedule 클라이언트와 응답 파싱 순수 함수
  yanolja.py             상품 페이지 HTML 클라이언트와 __NEXT_DATA__ 파싱 순수 함수
  maxerve.py             발렛 예약 페이지 정원·예약 건수 클라이언트와 파싱 순수 함수
  state.py               상태 파일 입출력, 상태 전이, 알림 판단 순수 함수
  notifier.py            ntfy 전송
  monitor.py             1회 조회 오케스트레이션과 반복 루프
tests/                   테스트, fixtures/에 실제 응답 형태
monitors.json            실제 감시 설정
monitors.example.json    형식 예시
state/availability.json  회차별 상태 (Actions가 커밋한다)
```

## 문제 해결

**알림이 안 온다**
`uv run booking-slot-watch send-test-notification`으로 경로부터 확인한다. 성공하는데 안 보이면 앱 구독 토픽이 다르다. 실패하면 `NTFY_TOPIC`이 비었거나 서버에 못 닿는다.

**회차가 계속 `unknown`이다**
로그의 `error=` 값을 본다.
- `slot_not_found` — 그 날짜에 다른 회차는 있는데 **지정한 시간이 없다.** `monitors.json`의 `times`가 실제 회차와 다르다. 이게 가장 흔한 원인이다.
- `empty_schedule` — 그 날짜에 회차가 아예 없다. 판매일이 아니다.
- `variant_not_found` — 야놀자 상품 페이지에 **지정한 variantId가 없다.** `list-variants`로 ID를 다시 확인한다.
- `malformed_response` — 네이버가 응답 구조를 바꿨거나, 야놀자가 상품 페이지 대신 Cloudflare 챌린지·대기열 페이지를 돌려줬거나, maxerve 예약 페이지의 정원 JS 형식이 바뀌었거나 건수 응답이 숫자가 아니다. 계속되면 파서나 요청 헤더를 손봐야 한다.
- `rate_limited` — 403/429다. 자동으로 백오프하지만 계속되면 `CHECK_INTERVAL_SEC`를 올린다.

**매진인데 알림이 왔다 / 잔여가 있는데 안 온다**
`stock=0`인 회차는 정원 자체가 0이라 화면에 "매진"으로 보이지만 취소가 나도 잔여가 생기지 않는다. 판매자가 정원을 열면 그때 알림이 간다.

**Actions job이 바로 실패한다**
exit code를 본다. `2`면 설정 오류다 — `NTFY_TOPIC` Secret이 없거나 `monitors.json`이 잘못됐다. `gh run view <RUN_ID> --log`로 첫 ERROR 줄을 확인한다.

**감시가 멈췄다**
`uv run booking-slot-watch has-active-targets`를 돌린다. `3`이면 만료되거나 비활성이라 정상 종료된 것이다. `0`인데 실행이 없으면 체인이 끊긴 것이므로 `gh workflow run monitor.yml`로 다시 시작한다(cron도 5시간 안에 복구한다).

**같은 알림이 여러 번 온다**
전송이 확인되지 않으면 `last_notified_remaining`을 갱신하지 않고 다음 루프에서 재시도한다. 상태를 원격에 남기지 못한 경우에도 다음 실행이 예전 상태로 시작해 재알림할 수 있다. 이때는 **`상태 저장 실패` ntfy 경고가 따로 온다** — 워크플로 로그를 뒤지지 않아도 알 수 있다.

**`감시 실패` 알림이 왔다**
연속 5회(약 4~6분) 동안 결과를 하나도 얻지 못했다는 뜻이다. 모든 회차 조회가 실패한 경우와 예상 못한 내부 오류로 회차가 통째로 날아간 경우를 함께 센다. 알림을 시도한 뒤 Naver 요청 Session을 한 번 초기화하고, job·조회 주기·연결 실행은 그대로 유지한 채 다음 회차에서 재시도한다.

Actions 로그의 `error=` 값을 본다. `error=` 값이 있으면 `malformed_response`(파서 수정 필요)인지 `rate_limited`(간격 상향)인지 판단한다. `error=`가 아예 없고 `예상 못한 오류` 스택 트레이스만 있으면 코드 버그다.

전송에 성공할 때까지 회차마다 다시 시도하지만, 한 번 성공하면 해당 장애가 해소될 때까지 반복하지 않는다. 이후 하나라도 정상 조회하면 장애 상태를 먼저 해제하고 `감시 복구` 알림을 한 번 보낸다. 복구 알림 전송에 실패하면 다음 성공 회차에서 다시 시도하되, 그 사이 새 장애가 나면 새 `감시 실패` 알림도 보낸다. **job은 실패시키지 않는다** — 연결 실행을 끊고 지연이 큰 cron에 복구를 맡기지 않기 위해서다.

**`상태 저장 실패` 알림이 왔다**
상태 파일을 원격에 남기지 못했다. 다음 실행이 예전 상태로 시작하므로 같은 알림이 다시 올 수 있다. 감시 자체는 계속된다.

본문이 두 가지를 구분한다.

- `rebase 실패(충돌 또는 인증)` — `git pull --rebase`가 실패했다. 상태 파일 충돌일 수도 있고, checkout이 저장한 인증 정보가 깨진 것일 수도 있다. Actions 로그의 `Commit state` 단계에서 실제 git 오류를 확인한다.
- `푸시 2회 실패` — rebase는 됐지만 push가 두 번 다 밀렸다. 보통 다른 실행과의 경합이다.

어느 쪽이든 다음 실행이 원격의 최신 상태를 다시 읽으므로 수동 개입은 필요하지 않다.

일일 Heartbeat도 이 상황에서는 제목이 `조회 실패 중`으로 바뀐다. `정상 작동 중`이라고 오는 동안은 최소 한 회차라도 성공하고 있다는 뜻이다.

## 주의

- **공개 저장소다.** `monitors.json`의 예약 URL·모니터 이름·날짜·시간, 상태 파일에 기록된 잔여 수량, Actions 로그가 모두 공개된다. `NTFY_TOPIC`과 `NTFY_TOKEN`은 Secret에만 저장한다.
- **네이버 GraphQL은 공식 공개 API가 아니다.** 웹 프런트엔드가 쓰는 내부 인터페이스에 의존하므로 네이버가 응답 구조를 바꾸면 동작이 깨진다. 실제로 참고했던 저장소가 쓰던 `saleStartDate` 필드는 이미 스키마에서 사라졌다.
- **야놀자 상품 페이지의 `__NEXT_DATA__`도 공개 API가 아니다.** 페이지에 Cloudflare 봇 관리가 걸려 있어 GitHub Actions IP에서 챌린지 페이지를 받을 수 있다. 그러면 `malformed_response`나 `rate_limited`가 이어지고 `감시 실패` 알림이 온다.
- **maxerve 예약 페이지와 `usedate_check.aspx`도 공개 API가 아니다.** 정원을 페이지 JS에서 읽으므로 형식이 바뀌면 `malformed_response`가 이어지고 조회 실패 알림이 온다. 이때도 잔여석을 지어내지 않는다.
- Actions를 무기한 상시 서버로 쓰는 것은 보장된 운영 모델이 아니다. 모든 감시 대상에는 끝(회차 시각·입차 시각·판매 종료일)이 있어 다 지나면 연결 실행이 멈춘다. 야놀자는 상품 페이지를 한 번도 읽지 못하면 판매 종료일을 알 수 없어 감시가 이어진다. 이때는 조회 실패 알림이 오므로 `enabled`를 끄거나 `expires_at`을 넣는다.
- 이 도구는 알림만 보낸다. 예약은 사람이 한다.

## 설계 문서

- [`CLAUDE_HANDOFF.md`](CLAUDE_HANDOFF.md): 구현 요청 핵심 요약
- [`docs/PROJECT_SPEC.md`](docs/PROJECT_SPEC.md): 기능·범위·상태 전이 명세
- [`docs/CONFIG_AND_STATE.md`](docs/CONFIG_AND_STATE.md): 설정 및 상태 JSON 형식
- [`docs/GITHUB_ACTIONS.md`](docs/GITHUB_ACTIONS.md): 장시간 Actions 운영 설계
- [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md): 단계별 구현·테스트·완료 기준
- [`docs/REFERENCES.md`](docs/REFERENCES.md): 참고 저장소와 채택·제외할 부분

## 라이선스

[MIT](LICENSE)
