# 인천공항 T1 발렛(maxerve) 빈자리 감시 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** maxerve 예약 사이트의 입차일별 일반 주차대행 잔여석(정원 − 예약 건수)을 감시해, 만차가 풀리면 ntfy로 알린다.

**Architecture:** 야놀자를 붙인 방식 그대로 세 번째 제공자를 추가한다. `maxerve.py`가 예약 페이지 HTML에서 정원 규칙을, `usedate_check.aspx`에서 날짜별 예약 건수를 읽는 순수 파서와 `RetryingClient` 하위 클라이언트를 제공한다. 설정은 URL 호스트로 제공자를 가르고 `dates` 배열을 받으며, `monitor.py`가 한 묶음(페이지 GET 1회 + 날짜별 POST 1회)으로 조회해 기존 상태 전이·알림 경로에 태운다.

**Tech Stack:** Python(`uv run`), `requests`, `pytest` + `responses`, `ruff`, `mypy`.

**Spec:** `docs/superpowers/specs/2026-12-14-maxerve-valet-design.md`

> **실행 후 변경(2026-12-14):** 아래 계획의 `dates` 배열 + 필수 `expires_at`은 실행 뒤 네이버와 같은 `targets`(`date`·필수 `times`, 입차 시각 하나)로 바뀌었다. `expires_at`은 세 제공자 모두 선택이고 날짜만 써도 된다(23:59 KST). 야놀자는 판매 종료일을 자동으로 읽는다. 현재 형식은 spec의 "감시 끝" 항목을 따른다. 이 문서는 실행 기록으로 남겨 둔다.

## Global Constraints

- 알림만 한다. 양식 입력·`sendalimtalk.aspx`·`check_auth.aspx`·`ajax_ins_api.aspx` 호출 금지.
- 일반 주차대행 `v_type=D`만. 프리미엄(`P`) 없음.
- 공개 저장소: 전화번호·차량번호·편명·차종을 코드·설정·상태·테스트·문서·로그 어디에도 넣지 않는다.
- 조회 실패는 매진도 잔여석도 아니다. 파싱 불가·비정수 응답은 `FetchError(kind="malformed_response")`.
- 모든 실행은 `uv run`. `uv run --extra dev ruff check .`, `uv run --extra dev mypy`, `uv run --extra dev pytest` 통과.
- `pyproject.toml`·`.github/workflows/*`는 바꾸지 않는다.
- 작업 브랜치 `feat/maxerve-valet`에서 태스크마다 커밋한다. `main` 병합·push는 사용자 승인 후(병합 시 squash 금지).

## Review Focus

1. 예약 건수 응답이 숫자가 아님(HTML 오류 페이지, 빈 본문, `-1`, `700.0`) → `malformed_response`, 기존 상태 유지. 사이트 JS처럼 0건으로 읽으면 "700석 잔여" 오알림이 난다. → Task 1 `test_booked_count_rejects_non_integer_bodies`.
2. 페이지에 `cnt = N` 대입이 이해한 형식 외로 하나 더 생김(예: 새 기간 규칙을 다른 문법으로 추가) → 조용히 기본 정원을 쓰지 말고 `malformed_response`. → Task 1 `test_unrecognised_cnt_assignment_is_malformed`.
3. 예약 건수가 정원보다 큼(정원 축소, 701/700) → 잔여 0(음수 금지), 매진으로 기록. → Task 3 `test_valet_overbooked_date_is_sold_out_not_negative`.
4. 두 모니터가 같은 날짜를 감시 → 날짜별 POST는 1회, 상태 키는 모니터별로 독립. → Task 3 `test_same_valet_date_in_two_monitors_posts_once`.
5. 입차 당일 → 감시 유지(사이트가 당일 예약을 받는다), 전날 이전 날짜는 제외. → Task 2 `test_active_monitors_keeps_today_and_drops_past_valet_dates`.

---

### Task 1: maxerve 파서와 클라이언트

**Files:**
- Create: `src/booking_slot_watch/maxerve.py`
- Create: `tests/fixtures/maxerve_reserve.html` — 2026-12-14에 `GET https://maxerve-mparking.com/reserve/`로 받은 실제 페이지에서 정원 판정 함수(`fnc_valet_sel`)만 원문 그대로 잘라 낸다 (업체 약관·예시 입력값은 넣지 않는다)
- Create: `tests/test_maxerve.py`

**Interfaces:**
- Produces:
  - `RESERVE_URL = "https://maxerve-mparking.com/reserve/"`
  - `COUNT_URL = "https://maxerve-mparking.com/reserve/usedate_check.aspx"`
  - `NORMAL_VALET_TYPE = "D"`
  - `class MaxerveApiError(FetchError)`
  - `@dataclass(frozen=True) class CapacityOverride: start: date; end: date; capacity: int`
  - `@dataclass(frozen=True) class CapacityRule: default: int; overrides: tuple[CapacityOverride, ...]` + 메서드 `capacity_for(self, target: date) -> int` (첫 번째로 `start <= target <= end`인 override, 없으면 `default`)
  - `parse_capacity_rule(html: str) -> CapacityRule`
  - `parse_booked_count(text: str) -> int`
  - `class MaxerveClient(RetryingClient)`: `error_class = MaxerveApiError`, `session_label = "Maxerve"`, `fetch_capacity_rule(self) -> CapacityRule`(GET `RESERVE_URL`), `fetch_booked_count(self, target: date) -> int`(POST `COUNT_URL`, `data={"u_date": target.isoformat(), "v_type": NORMAL_VALET_TYPE}`). 둘 다 `_run_with_retry`로 감싼다. 헤더는 `yanolja.py`의 `DEFAULT_HEADERS`와 같은 브라우저 UA·`Accept-Language`를 이 모듈에 따로 둔다.

**파싱 규칙(`parse_capacity_rule`):**
- 기본값: `var\s+cnt\s*=\s*(\d+)\s*;` 가 **정확히 1회**. 0회·2회 이상이면 malformed.
- 기간 규칙: `if\s*\(\s*post_use_date\s*>=\s*"(\d{4}-\d{2}-\d{2})"\s*&&\s*post_use_date\s*<=\s*"(\d{4}-\d{2}-\d{2})"\s*\)\s*\{\s*cnt\s*=\s*(\d+)\s*;` 0회 이상.
- 안전장치: 페이지 전체의 `\bcnt\s*=\s*\d+` 대입 수가 `1 + len(overrides)`와 다르면 malformed(이해하지 못한 규칙이 있다).
- `parse_booked_count`: `text.strip()`이 `^\d+$`가 아니면 malformed.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_maxerve.py`, 기존 `test_yanolja.py`의 fixture 로딩·`responses` 패턴을 따른다)

```python
def test_parses_capacity_rule_from_real_page() -> None:
    rule = parse_capacity_rule(fixture_html())
    assert rule.default == 700
    assert rule.overrides == (CapacityOverride(date(2027, 1, 1), date(2027, 2, 28), 300),)

@pytest.mark.parametrize(("target", "expected"), [
    (date(2026, 12, 24), 700), (date(2026, 12, 31), 700),
    (date(2027, 1, 1), 300), (date(2027, 2, 28), 300), (date(2027, 3, 1), 700),
])
def test_capacity_for_applies_override_ranges_inclusively(target: date, expected: int) -> None: ...

def test_missing_default_cnt_is_malformed() -> None:      # fixture에서 "var cnt = 700;" 제거
def test_duplicated_default_cnt_is_malformed() -> None:   # "var cnt = 700;"을 한 번 더 삽입
def test_unrecognised_cnt_assignment_is_malformed() -> None:  # "cnt = 500;"을 다른 문법(예: `if (x) cnt = 500;`)으로 삽입
    with pytest.raises(MaxerveApiError) as excinfo: ...
    assert excinfo.value.kind == "malformed_response"

@pytest.mark.parametrize("body", ["700", " 700\r\n", "0"])
def test_booked_count_parses_integer_bodies(body: str) -> None: ...  # 700, 700, 0

@pytest.mark.parametrize("body", ["", "<html>오류</html>", "-1", "700.0", "seven"])
def test_booked_count_rejects_non_integer_bodies(body: str) -> None: ...  # kind == "malformed_response"

@responses.activate
def test_fetch_booked_count_posts_date_and_normal_valet_type() -> None:
    responses.add(responses.POST, COUNT_URL, body="699")
    assert client().fetch_booked_count(date(2026, 12, 24)) == 699
    assert responses.calls[0].request.body == "u_date=2026-12-24&v_type=D"

@responses.activate
def test_fetch_capacity_rule_gets_the_reserve_page() -> None: ...  # GET RESERVE_URL → default 700

@responses.activate
def test_http_500_is_retried_then_raised_as_http_error() -> None: ...  # 3회 호출, kind == "http_error"
```

- [ ] **Step 2: 실패 확인** — `uv run --extra dev pytest tests/test_maxerve.py -q` → `ModuleNotFoundError: booking_slot_watch.maxerve`
- [ ] **Step 3: `src/booking_slot_watch/maxerve.py` 구현** — 위 Interfaces와 파싱 규칙대로. 모듈 docstring에 "사이트 JS는 비정수 응답을 0건으로 읽지만 여기서는 malformed로 다룬다"를 적는다.
- [ ] **Step 4: 통과 확인** — `uv run --extra dev pytest tests/test_maxerve.py -q` → all passed
- [ ] **Step 5: 커밋**

```powershell
git add src/booking_slot_watch/maxerve.py tests/test_maxerve.py tests/fixtures/maxerve_reserve.html
git commit -m "feat: add maxerve valet capacity and booked-count parser"
```

### Task 2: 모델과 설정(`dates`)

**Files:**
- Modify: `src/booking_slot_watch/models.py`
- Modify: `src/booking_slot_watch/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces (`models.py`):
  - `Provider = Literal["naver", "yanolja", "maxerve"]`, `MonitorConfig.provider`가 `MaxerveValet`이면 `"maxerve"`.
  - `@dataclass(frozen=True) class MaxerveValet` — 필드 없음(사이트가 하나).
  - `MonitorConfig.identifiers: BookingIdentifiers | YanoljaProduct | MaxerveValet`, 새 필드 `dates: tuple[date, ...] = ()`(maxerve 전용).
  - `ValetSlotRequest = tuple[MonitorConfig, date]`
  - `@dataclass(frozen=True) class ValetRequest: slots: tuple[ValetSlotRequest, ...]`
  - `FetchRequest = ScheduleRequest | VariantRequest | ValetRequest`
- Produces (`config.py`):
  - `parse_monitor_url`: 호스트 `maxerve-mparking.com` 또는 `www.maxerve-mparking.com`, 경로 `^/reserve/?$` → `MaxerveValet()`. 경로가 다르면 `ConfigError`. 최종 오류 문구에 maxerve도 언급.
  - `_MONITOR_KEYS`에 `"dates"` 추가. `_parse_dates(raw: Any) -> tuple[date, ...]`(None → `()`, 배열 아님·형식 오류·중복 → `ConfigError`, 날짜 파싱은 기존 `_parse_date` 재사용).
  - `_build_monitor`: maxerve는 `targets`·`variants` 금지, 활성이면 `dates` 1개 이상. 네이버·야놀자는 `dates` 금지. maxerve는 활성이면 `expires_at`(입차 시각) 필수(사용자 결정 2026-12-14: 입차 시각 이후 감시는 의미 없음), `notify_when_remaining_at_least`는 일반 규칙(≥1).
  - `active_monitors`: maxerve는 `date >= now_kst.date()`인 날짜만 남기고, 남은 게 없으면 제외. `replace(monitor, dates=...)`.
  - `group_requests`: 활성 maxerve 모니터의 모든 `(monitor, date)`를 하나의 `ValetRequest`로. 순서는 네이버 → 야놀자 → maxerve. maxerve가 없으면 `ValetRequest`를 만들지 않는다.
  - `target_count`: `+ len(monitor.dates)`.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_config.py`에 `VALET_URL = "https://maxerve-mparking.com/reserve/"`와 `valet_dict(**overrides)` 헬퍼 추가: `id="icn-valet"`, `name="인천공항 T1 발렛"`, `enabled=True`, `url=VALET_URL`, `dates=["2026-12-24", "2026-12-31"]`)

```python
@pytest.mark.parametrize("url", [VALET_URL, "https://maxerve-mparking.com/reserve", "https://www.maxerve-mparking.com/reserve/"])
def test_maxerve_reserve_url_parses_to_maxerve_valet(url: str) -> None:
    assert parse_monitor_url(url) == MaxerveValet()

@pytest.mark.parametrize("url", ["https://maxerve-mparking.com/", "https://maxerve-mparking.com/reserve/usedate_check.aspx"])
def test_rejects_maxerve_url_that_is_not_the_reserve_page(url: str) -> None: ...

def test_loads_maxerve_monitor_with_dates(tmp_path) -> None:
    # identifiers == MaxerveValet(), dates == (date(2026,12,24), date(2026,12,31)), provider == "maxerve", targets == variants == ()
def test_rejects_maxerve_monitor_with_targets(tmp_path) -> None:   # match="targets"
def test_rejects_maxerve_monitor_with_variants(tmp_path) -> None:  # match="variants"
def test_rejects_naver_monitor_with_dates(tmp_path) -> None:       # match="dates"
def test_rejects_yanolja_monitor_with_dates(tmp_path) -> None:     # match="dates"
def test_rejects_enabled_maxerve_monitor_without_dates(tmp_path) -> None:  # dates=[] 그리고 키 삭제 둘 다
def test_rejects_duplicate_maxerve_dates(tmp_path) -> None:        # ["2026-12-24", "2026-12-24"]
def test_rejects_malformed_maxerve_date(tmp_path) -> None:         # ["2026-12-24T17:00"]

def test_active_monitors_keeps_today_and_drops_past_valet_dates(tmp_path) -> None:
    now = datetime(2026, 12, 24, 16, 0, tzinfo=KST)
    (monitor,) = active_monitors(config, now)
    assert monitor.dates == (date(2026, 12, 24), date(2026, 12, 31))
    now = datetime(2026, 12, 25, 0, 0, tzinfo=KST)
    assert active_monitors(config, now)[0].dates == (date(2026, 12, 31),)

def test_maxerve_monitor_is_inactive_after_its_last_date(tmp_path) -> None:  # 2027-01-01 → ()
def test_maxerve_monitor_stops_at_expires_at(tmp_path) -> None:             # expires_at 2026-12-24T17:00+09:00, now 17:01 → ()

def test_groups_all_valet_dates_into_one_request_after_other_providers(tmp_path) -> None:
    # 네이버 1 + 야놀자 1 + maxerve 2개 모니터 → 마지막 요청이 ValetRequest, slots 날짜 순서 보존
def test_target_count_includes_valet_dates(tmp_path) -> None:  # == 2
```

- [ ] **Step 2: 실패 확인** — `uv run --extra dev pytest tests/test_config.py -q` → `ImportError: cannot import name 'MaxerveValet'`
- [ ] **Step 3: `models.py`·`config.py` 구현** — 위 Interfaces대로. 오류 문구는 기존 야놀자 문구 형식(`"maxerve 모니터에는 targets를 쓸 수 없다(dates를 쓴다)"` 등)을 따른다.
- [ ] **Step 4: 통과 확인** — `uv run --extra dev pytest tests/test_config.py -q` → all passed. `uv run --extra dev mypy`가 `monitor.py`의 `_fingerprint`·`_observe`에서 새 유니언 때문에 실패하면 Task 3에서 해결되므로 여기서는 config 테스트만 본다.
- [ ] **Step 5: 커밋**

```powershell
git add src/booking_slot_watch/models.py src/booking_slot_watch/config.py tests/test_config.py
git commit -m "feat: accept maxerve valet monitors with entry dates"
```

### Task 3: 조회 오케스트레이션과 상태 키

**Files:**
- Modify: `src/booking_slot_watch/state.py` (`valet_key` 추가)
- Modify: `src/booking_slot_watch/monitor.py` (`Clients`, `_observe`, `_observe_valet`, `_fingerprint`)
- Modify: `src/booking_slot_watch/__main__.py` (`_clients()`에 `maxerve=MaxerveClient()`, 파서 description에 maxerve 언급)
- Modify: `tests/test_monitor.py`, `tests/test_loop.py` (`make_clients`에 `maxerve=MaxerveClient(sleep=lambda _: None)`)
- Test: `tests/test_state.py` (`valet_key`)

**Interfaces:**
- Consumes: Task 1 `MaxerveClient.fetch_capacity_rule()`, `fetch_booked_count(date)`, `CapacityRule.capacity_for(date)`, `RESERVE_URL`, `COUNT_URL`; Task 2 `MaxerveValet`, `ValetRequest`, `MonitorConfig.dates`.
- Produces:
  - `state.valet_key(monitor_id: str, target_date: date) -> str` → `"{monitor_id}:valet:{YYYY-MM-DD}"`
  - `Clients.maxerve: MaxerveClient` (`reset_session`·`close`에 포함)
  - `_observe_valet(client: MaxerveClient, request: ValetRequest) -> list[Observation]`
  - `_fingerprint(MaxerveValet())` → `"maxerve/reserve"`

**`_observe_valet` 동작:**
- 정원 규칙: `_fetch(client.fetch_capacity_rule, slots=request.slots, request_label="maxerve:reserve")` 1회. 실패하면 모든 날짜가 그 `kind`로 실패.
- 예약 건수: 서로 다른 날짜마다 1회만 POST(같은 날짜를 감시하는 모니터가 여럿이어도), `request_label=날짜 ISO`. 실패는 그 날짜의 관측만 실패.
- 성공 관측: `remaining = max(capacity - booked, 0)`, `key=valet_key(monitor.id, d)`, `log_label=d.isoformat()`, `notify_label=f"{d.isoformat()} 일반 주차대행"`, `show_remaining=True`, `details=(f"예약 현황: {booked}/{capacity}",)`.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_monitor.py`에 `# --- maxerve 발렛 ---` 절. 헬퍼: `valet_entry(**overrides)` — `id="icn-valet"`, `url=RESERVE_URL`, `dates=["2026-12-24"]`; `add_reserve_page(html=fixture, status=200)`; `add_count(body, status=200)` — `responses.POST, COUNT_URL`. 기존 `NOW`(2026-07-28)가 날짜 이전이라 활성이다)

```python
def test_valet_full_date_is_recorded_as_sold_out(tmp_path) -> None:
    # count "700" → status sold_out, remaining 0, fingerprint "maxerve/reserve", ntfy 0건, (checked, failed, sent) == (1, 0, 0)

def test_valet_opening_notifies_with_remaining_and_counts(tmp_path) -> None:
    # count "699" → 알림 1건
    # decode_title(Title) == "[인천공항 T1 발렛] 예약 가능 — 2026-12-24 일반 주차대행"
    # Click == RESERVE_URL, 본문에 "잔여 수량: 1"과 "예약 현황: 699/700"
    # state.slots[valet_key("icn-valet", date(2026,12,24))].last_notified_remaining == 1

def test_valet_reopen_notifies_once(tmp_path) -> None:  # 700 → 699(알림 1) → 699(알림 0)

def test_valet_non_integer_count_is_unknown_not_available(tmp_path) -> None:
    # count "<html>오류</html>" → status unknown, last_error "malformed_response", ntfy 0건

def test_valet_page_failure_fails_every_date_and_skips_count_requests(tmp_path) -> None:
    # 페이지 500, dates 두 개 → 두 관측 모두 실패(kind http_error), COUNT_URL 호출 0건

def test_valet_count_failure_for_one_date_keeps_the_other(tmp_path) -> None:
    # 12/24 → 500, 12/31 → "700" (responses matcher로 u_date 구분) → 12/24 unknown, 12/31 sold_out

def test_valet_overbooked_date_is_sold_out_not_negative(tmp_path) -> None:  # "701" → remaining 0

def test_same_valet_date_in_two_monitors_posts_once(tmp_path) -> None:
    # 모니터 a·b 둘 다 2026-12-24 → COUNT_URL 호출 1건, 페이지 GET 1건, 상태 키 2개("a:valet:2026-12-24", "b:valet:2026-12-24")

def test_valet_failure_preserves_the_previous_state(tmp_path) -> None:  # 699(available) 뒤 "오류" → available 유지, consecutive_errors 1
```

`tests/test_state.py`에 `test_valet_key_format`: `valet_key("icn", date(2026, 12, 24)) == "icn:valet:2026-12-24"`.

- [ ] **Step 2: 실패 확인** — `uv run --extra dev pytest tests/test_monitor.py tests/test_state.py -q` → `ImportError`(`valet_key`) 또는 `TypeError`(`Clients`에 `maxerve` 없음)
- [ ] **Step 3: `state.py`·`monitor.py`·`__main__.py` 구현, `tests/test_loop.py`·`tests/test_monitor.py`의 `make_clients` 갱신**
- [ ] **Step 4: 통과 확인** — `uv run --extra dev pytest -q` 전체 → all passed, `uv run --extra dev mypy` → `Success`, `uv run --extra dev ruff check .` → `All checks passed!`
- [ ] **Step 5: 커밋**

```powershell
git add src/booking_slot_watch/state.py src/booking_slot_watch/monitor.py src/booking_slot_watch/__main__.py tests/test_monitor.py tests/test_loop.py tests/test_state.py
git commit -m "feat: monitor maxerve valet seats per entry date"
```

### Task 4: 조회 간격, 실제 설정, 문서

**Files:**
- Modify: `src/booking_slot_watch/monitor.py` — `DEFAULT_INTERVAL_SEC = 50.0`, `OUTAGE_ALERT_ITERATIONS` 주석 "조회 간격이 50~70초이므로 5회는 약 4~6분이다"
- Modify: `tests/test_loop.py:195`, `tests/test_loop.py:208` — 기본값 기대치 `(50.0, 20.0, 330.0)`
- Modify: `monitors.json` — 아래 두 모니터 추가(기존 덕수궁 항목은 그대로 둔다)
- Modify: `monitors.example.json` — maxerve 예시 1개 추가
- Modify: `README.md`, `docs/CONFIG_AND_STATE.md`, `docs/PROJECT_SPEC.md`(간격 70 → 50, 70~90 → 50~70), `docs/GITHUB_ACTIONS.md`(70~90 → 50~70)

`monitors.json`에 추가할 항목(개인정보 없음):

```json
{
  "id": "icn-t1-valet-20261224",
  "name": "인천공항 T1 발렛 (12/24 입차)",
  "enabled": true,
  "url": "https://maxerve-mparking.com/reserve/",
  "dates": ["2026-12-24"],
  "expires_at": "2026-12-24T17:00:00+09:00"
},
{
  "id": "icn-t1-valet-20261231",
  "name": "인천공항 T1 발렛 (12/31 입차)",
  "enabled": true,
  "url": "https://maxerve-mparking.com/reserve/",
  "dates": ["2026-12-31"],
  "expires_at": "2026-12-31T10:00:00+09:00"
}
```

README에 반영할 내용: 첫 문단과 "지원하는 것"에 maxerve 발렛(입차일별 잔여석 = 페이지 정원 − 예약 건수, 일반 주차대행만), "동작 방식" 도식에 maxerve 줄, "감시 대상 설정"에 `dates` 예시와 규칙(상태 키 `{id}:valet:{date}`, `targets`·`variants`와 배타, 당일까지 감시·`expires_at`으로 입차 시각에 끊기), 환경변수 표 `CHECK_INTERVAL_SEC` 기본값 `50`, GitHub Actions 운영 절의 "70~90초" → "50~70초", 문제 해결의 "약 6~8분" → "약 4~6분", 주의 절에 "maxerve 예약 페이지·`usedate_check.aspx`도 공개 API가 아니다. 정원은 페이지 JS에서 읽으므로 형식이 바뀌면 `malformed_response`가 이어진다", 프로젝트 구조에 `maxerve.py`. `docs/CONFIG_AND_STATE.md`의 필드 표·검증 규칙·활성 판정·상태 키·fingerprint 절에 같은 내용.

- [ ] **Step 1: 기본값 테스트 기대치를 50으로 바꾼다** → `uv run --extra dev pytest tests/test_loop.py -q` 실패 확인(`(70.0, 20.0, 330.0) != (50.0, ...)`)
- [ ] **Step 2: `DEFAULT_INTERVAL_SEC`·주석 수정** → 같은 명령 통과
- [ ] **Step 3: `monitors.json`·`monitors.example.json` 갱신** → `uv run booking-slot-watch validate-config` 출력에 `active=2`(오늘 2026-12-14 기준, 덕수궁은 만료), `uv run --extra dev pytest tests/test_config.py -q` 통과(저장소 설정 파일 로딩 테스트 포함)
- [ ] **Step 4: 문서 갱신** — 위 목록. `Grep`으로 `70~90`, `6~8분`, `CHECK_INTERVAL_SEC=70` 잔존 0건 확인
- [ ] **Step 5: 커밋**

```powershell
git add src/booking_slot_watch/monitor.py tests/test_loop.py monitors.json monitors.example.json README.md docs/CONFIG_AND_STATE.md docs/PROJECT_SPEC.md docs/GITHUB_ACTIONS.md
git commit -m "config: watch T1 valet seats for 12/24 and 12/31 entry, check every ~1 min"
```

### Task 5: 최종 검증과 실사이트 1회 조회

**Files:** 없음(검증만)

- [ ] **Step 1: 전체 정적 검사·테스트** — `uv run --extra dev ruff check .` → `All checks passed!`; `uv run --extra dev mypy` → `Success`; `uv run --extra dev pytest -q` → all passed
- [ ] **Step 2: 실사이트 `check-once`(ntfy 외부 발행 차단)** — 스크래치패드에 `NTFY_TOPIC=local-check`·`NTFY_SERVER_URL=http://127.0.0.1:9`를 담은 env 파일을 만들고, 상태는 스크래치패드 경로로 돌린다(저장소 `state/availability.json`을 건드리지 않는다). `--env-file`에는 슬래시 경로를 쓴다.
  `uv run --env-file <스크래치패드>/local.env booking-slot-watch check-once --state <스크래치패드>/state.json`
  기대 로그: `monitor=icn-t1-valet-20261224 target=2026-12-24 status=sold_out remaining=0`과 12/31 같은 줄(또는 자리가 났다면 `available`과 ntfy 전송 실패 경고). `error=` 없음.
- [ ] **Step 3: 결과 보고** — 테스트 결과, 실사이트 조회 로그, `gh workflow list`로 본 `monitor.yml` 활성 여부. `main` 병합·push·워크플로 활성화는 사용자 승인 후.
