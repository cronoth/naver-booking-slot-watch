"""단계 7 — check_once 오케스트레이션. 네이버와 ntfy를 모두 responses로 태운다."""

import json
import re
from datetime import date as date_type
from datetime import datetime
from datetime import time as time_type
from email.header import decode_header
from pathlib import Path
from typing import Any

import pytest
import requests
import responses
from responses import matchers

from booking_slot_watch.config import Config, load_config
from booking_slot_watch.maxerve import COUNT_URL, RESERVE_URL, MaxerveClient
from booking_slot_watch.monitor import Clients, check_once, should_send_heartbeat
from booking_slot_watch.naver import GRAPHQL_URL, KST, NaverBookingClient
from booking_slot_watch.notifier import DEFAULT_SERVER_URL, Notifier, NtfyConfig
from booking_slot_watch.state import SlotState, State, slot_key, valet_key, variant_key
from booking_slot_watch.yanolja import YanoljaClient, product_url

TOPIC = "topic-for-tests"
NTFY_URL = f"{DEFAULT_SERVER_URL}/{TOPIC}"

#: 기본 기준 시각은 Heartbeat 시각(07시) 전으로 둬서 알림 집계가 섞이지 않게 한다.
NOW = datetime(2026, 7, 28, 6, 30, 0, tzinfo=KST)
HEARTBEAT_NOW = datetime(2026, 7, 28, 14, 30, 12, tzinfo=KST)

URL_A = "https://m.booking.naver.com/booking/12/bizes/472710/items/7804183"
URL_B = "https://m.booking.naver.com/booking/6/bizes/333/items/444"

YANOLJA_URL = "https://leisure-web.yanolja.com/leisure/10374449"
PAGE_URL = product_url(10374449)
PREMIUM_V300 = 15375322
FIXTURES = Path(__file__).parent / "fixtures"
_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)


def yanolja_page(statuses: dict[int, str] | None = None) -> str:
    """fixture 페이지에서 지정한 옵션의 `variantStatusCode`만 바꾼 HTML."""
    html = (FIXTURES / "yanolja_product.html").read_text(encoding="utf-8")
    if not statuses:
        return html
    match = _NEXT_DATA.search(html)
    assert match is not None
    data = json.loads(match.group(1))
    for group in data["props"]["pageProps"]["product"]["productOptionGroups"]:
        for variant in group["variants"]:
            if variant["variantId"] in statuses:
                variant["variantStatusCode"] = statuses[variant["variantId"]]
    return html.replace(match.group(1), json.dumps(data, ensure_ascii=False))


def add_page(html: str, status: int = 200) -> None:
    responses.add(
        responses.GET, PAGE_URL, body=html, status=status, content_type="text/html; charset=utf-8"
    )


def yanolja_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "vivaldi",
        "name": "비발디 프리미엄",
        "enabled": True,
        "url": YANOLJA_URL,
        "variants": [PREMIUM_V300],
        "expires_at": "2099-01-01T00:00:00+09:00",
    }
    entry.update(overrides)
    return entry


def decode_title(raw: str) -> str:
    text, charset = decode_header(raw)[0]
    return text.decode(charset) if isinstance(text, bytes) else text


def make_clients(naver: Any = None) -> Clients:
    return Clients(
        naver=naver if naver is not None else NaverBookingClient(sleep=lambda _: None),
        yanolja=YanoljaClient(sleep=lambda _: None),
        maxerve=MaxerveClient(sleep=lambda _: None),
    )


def payload(*, remaining_at_1430: int = 0, sale: bool = True) -> dict[str, Any]:
    """tests/fixtures/hourly_schedule.json과 같은 형태의 응답을 만든다.

    12:30과 17:00은 항상 매진, 14:30만 잔여를 조절한다.
    """
    slots = {"12:30": (16, 16), "14:30": (16, 16 - remaining_at_1430), "17:00": (16, 16)}
    return {
        "data": {
            "schedule": {
                "bizItemSchedule": {
                    "hourly": [
                        {
                            "unitStartTime": f"2026-08-29 {hhmm}:00",
                            "unitBookingCount": booking,
                            "unitStock": stock,
                            "isUnitSaleDay": sale,
                            "__typename": "HourlySchedule",
                        }
                        for hhmm, (stock, booking) in slots.items()
                    ],
                    "__typename": "BizItemSchedule",
                },
                "__typename": "Schedule",
            }
        }
    }


def write_config(tmp_path: Path, monitors: list[dict[str, Any]]) -> Config:
    path = tmp_path / "monitors.json"
    path.write_text(
        json.dumps({"version": 1, "monitors": monitors}, ensure_ascii=False), encoding="utf-8"
    )
    return load_config(path)


def monitor_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "event",
        "name": "8월 29일 예약",
        "enabled": True,
        "url": URL_A,
        "targets": [{"date": "2026-08-29", "times": ["14:30"]}],
        "expires_at": "2026-08-29T17:00:00+09:00",
    }
    entry.update(overrides)
    return entry


def run(config: Config, state: State, now: datetime = NOW) -> Any:
    clients = make_clients()
    notifier = Notifier(NtfyConfig(topic=TOPIC))
    try:
        return check_once(config, state, clients=clients, notifier=notifier, now=now)
    finally:
        clients.close()
        notifier.close()


def ntfy_calls() -> list[Any]:
    return [call for call in responses.calls if call.request.url.startswith(DEFAULT_SERVER_URL)]


# --- 정상 판정 ------------------------------------------------------------


@responses.activate
def test_sold_out_slot_is_recorded_without_notification(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    state = State()

    outcome = run(write_config(tmp_path, [monitor_entry()]), state)

    slot = state.slots["event:2026-08-29:14:30"]
    assert slot.status == "sold_out"
    assert slot.last_notified_remaining is None
    assert ntfy_calls() == []
    assert (outcome.slots_checked, outcome.slots_failed, outcome.notifications_sent) == (1, 0, 0)


@responses.activate
def test_available_slot_notifies_and_records_the_sent_amount(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=2))
    responses.add(responses.POST, NTFY_URL, json={})
    state = State()

    outcome = run(write_config(tmp_path, [monitor_entry()]), state)

    slot = state.slots["event:2026-08-29:14:30"]
    assert (slot.status, slot.remaining) == ("available", 2)
    assert slot.last_notified_remaining == 2
    assert outcome.notifications_sent == 1
    assert len(ntfy_calls()) == 1


@responses.activate
def test_failed_notification_does_not_mark_the_slot_as_notified(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    state = State()

    outcome = run(write_config(tmp_path, [monitor_entry()]), state)

    slot = state.slots["event:2026-08-29:14:30"]
    assert slot.status == "available"
    assert slot.last_notified_remaining is None, "전송 실패를 성공처럼 기록하면 안 된다"
    assert outcome.notifications_sent == 0
    assert outcome.slots_failed == 0, "ntfy 실패는 조회 실패가 아니다"


@responses.activate
def test_reopen_is_retried_when_the_send_fails_after_an_earlier_success(tmp_path: Path) -> None:
    """5석 알림 성공 → 매진 → 1석 재개방 전송 실패 → 다시 알린다.

    낡은 `last_notified_remaining=5`가 남으면 다음 조회에서 `1 > 5`가 거짓이라
    재개방 알림이 영구히 묻힌다. 이 프로젝트가 존재하는 이유가 그 알림 한 통이다.
    """
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=5))
    responses.add(responses.POST, NTFY_URL, json={})
    assert run(config, state).notifications_sent == 1

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    run(config, state)
    assert state.slots["event:2026-08-29:14:30"].status == "sold_out"

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    assert run(config, state).notifications_sent == 0

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(config, state)

    assert outcome.notifications_sent == 1, "전송에 성공할 때까지 다시 시도해야 한다"
    assert state.slots["event:2026-08-29:14:30"].last_notified_remaining == 1


@responses.activate
def test_increase_alert_failure_does_not_notify_on_a_later_decrease(tmp_path: Path) -> None:
    """증가 알림 실패를 재개방과 같이 다루면, 수량이 줄었을 때 잘못 알린다.

    5석은 이미 알렸으므로 4석은 새 정보가 아니다. 예약 가능 상태에서 감소는
    알리지 않는다는 계약을 증가 알림 실패가 깨면 안 된다.
    """
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=5))
    responses.add(responses.POST, NTFY_URL, json={})
    assert run(config, state).notifications_sent == 1

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=6))
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    assert run(config, state).notifications_sent == 0

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=4))
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(config, state)

    assert outcome.notifications_sent == 0, "증가 알림 실패가 감소 알림을 만들어내면 안 된다"


@responses.activate
def test_increase_alert_is_retried_while_the_amount_stays_high(tmp_path: Path) -> None:
    """수량이 계속 높으면 증가 알림은 다시 시도해야 한다."""
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=5))
    responses.add(responses.POST, NTFY_URL, json={})
    run(config, state)

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=6))
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    run(config, state)

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=6))
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(config, state)

    assert outcome.notifications_sent == 1
    assert state.slots["event:2026-08-29:14:30"].last_notified_remaining == 6


@responses.activate
def test_notification_is_retried_on_the_next_run(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    config = write_config(tmp_path, [monitor_entry()])
    state = State()
    run(config, state)

    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(config, state)

    assert outcome.notifications_sent == 1
    assert state.slots["event:2026-08-29:14:30"].last_notified_remaining == 1


# --- 조회 실패 ------------------------------------------------------------


@responses.activate
def test_api_failure_preserves_the_previous_state(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    config = write_config(tmp_path, [monitor_entry()])
    state = State()
    run(config, state)
    responses.reset()

    responses.add(responses.POST, GRAPHQL_URL, json={}, status=429)
    outcome = run(config, state)

    slot = state.slots["event:2026-08-29:14:30"]
    assert slot.status == "sold_out", "조회 실패를 매진/unknown으로 덮어쓰면 안 된다"
    assert slot.remaining == 0
    assert slot.consecutive_errors == 1
    assert slot.last_error == "rate_limited"
    assert (outcome.slots_checked, outcome.slots_failed) == (1, 1)
    assert ntfy_calls() == []


@responses.activate
def test_missing_target_time_is_unknown_not_sold_out(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    entry = monitor_entry(targets=[{"date": "2026-08-29", "times": ["13:00"]}])

    outcome = run(write_config(tmp_path, [entry]), state := State())

    slot = state.slots["event:2026-08-29:13:00"]
    assert slot.status == "unknown"
    assert slot.last_error == "slot_not_found"
    assert outcome.slots_failed == 1


@responses.activate
def test_empty_schedule_is_distinguished_from_a_missing_time(tmp_path: Path) -> None:
    empty = payload()
    empty["data"]["schedule"]["bizItemSchedule"]["hourly"] = []
    responses.add(responses.POST, GRAPHQL_URL, json=empty)

    run(write_config(tmp_path, [monitor_entry()]), state := State())

    assert state.slots["event:2026-08-29:14:30"].last_error == "empty_schedule"


@responses.activate
def test_error_alert_fires_at_the_configured_threshold(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    responses.add(responses.POST, NTFY_URL, json={})
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    sent = [run(config, state).notifications_sent for _ in range(4)]

    assert sent == [0, 0, 1, 0], "임계값에 도달한 회차에만 운영 알림"


@responses.activate
def test_error_alert_is_retried_until_the_send_succeeds(tmp_path: Path) -> None:
    """임계값에 도달한 그 회차에만 보내면, 그때 ntfy가 실패하면 장애를 아무도 모른다."""
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    responses.add(responses.POST, NTFY_URL, json={}, status=500)
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    for _ in range(3):
        run(config, state)
    assert state.slots["event:2026-08-29:14:30"].consecutive_errors == 3

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(config, state)

    assert outcome.notifications_sent == 1, "임계값을 넘긴 뒤에도 전송 성공까지 시도해야 한다"


@responses.activate
def test_error_alert_fires_again_after_a_recovery(tmp_path: Path) -> None:
    """정상 조회가 한 번이라도 있으면 다음 장애에서 다시 알려야 한다."""
    config = write_config(tmp_path, [monitor_entry()])
    state = State()
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    responses.add(responses.POST, NTFY_URL, json={})
    for _ in range(3):
        run(config, state)

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    run(config, state)

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    responses.add(responses.POST, NTFY_URL, json={})
    sent = [run(config, state).notifications_sent for _ in range(3)]

    assert sent == [0, 0, 1]


@responses.activate
def test_changing_the_product_url_resets_the_slot_state(tmp_path: Path) -> None:
    """같은 id로 URL만 바꾸면 이전 상품의 알림 기록이 새 상품에 적용돼 알림이 누락된다."""
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=5))
    responses.add(responses.POST, NTFY_URL, json={})
    state = State()
    assert run(write_config(tmp_path, [monitor_entry()]), state).notifications_sent == 1

    responses.reset()
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    outcome = run(write_config(tmp_path, [monitor_entry(url=URL_B)]), state)

    assert outcome.notifications_sent == 1, "다른 상품이면 이전 알림 기록을 쓰지 않는다"


@responses.activate
def test_same_product_keeps_the_slot_state(tmp_path: Path) -> None:
    """지문이 같으면 초기화하지 않는다. 매 회차 초기화되면 알림이 중복된다."""
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    sent = [run(config, state).notifications_sent for _ in range(3)]

    assert sent == [1, 0, 0]


@responses.activate
def test_legacy_slot_without_a_fingerprint_is_not_reset(tmp_path: Path) -> None:
    """지문이 없는 기존 상태 파일을 읽어도 배포 직후 알림이 중복되면 안 된다."""
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    legacy = SlotState(
        status="available",
        remaining=1,
        last_checked_at=None,
        last_changed_at=None,
        last_notified_remaining=1,
        consecutive_errors=0,
        last_error=None,
    )
    assert legacy.fingerprint is None
    state = State(slots={"event:2026-08-29:14:30": legacy})

    outcome = run(write_config(tmp_path, [monitor_entry()]), state)

    assert outcome.notifications_sent == 0


@responses.activate
def test_one_failing_monitor_does_not_stop_the_others(tmp_path: Path) -> None:
    def graphql(request: Any) -> tuple[int, dict[str, str], str]:
        item = json.loads(request.body or "")["variables"]["scheduleParams"]["bizItemId"]
        if item == "444":  # URL_B 상품만 계속 실패시킨다
            return 500, {}, json.dumps({})
        return 200, {}, json.dumps(payload(remaining_at_1430=1))

    responses.add_callback(
        responses.POST, GRAPHQL_URL, callback=graphql, content_type="application/json"
    )
    responses.add(responses.POST, NTFY_URL, json={})
    entries = [
        monitor_entry(id="broken", url=URL_B, targets=[{"date": "2026-08-29", "times": ["14:30"]}]),
        monitor_entry(id="ok"),
    ]

    outcome = run(write_config(tmp_path, entries), state := State())

    assert outcome.slots_failed == 1
    assert outcome.notifications_sent == 1
    assert state.slots["ok:2026-08-29:14:30"].status == "available"
    assert state.slots["broken:2026-08-29:14:30"].status == "unknown"


# --- 그룹화와 집계 --------------------------------------------------------


@responses.activate
def test_same_product_and_date_uses_a_single_graphql_call(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    entry = monitor_entry(targets=[{"date": "2026-08-29", "times": ["14:30", "12:30", "17:00"]}])

    outcome = run(write_config(tmp_path, [entry]), State())

    graphql_calls = [c for c in responses.calls if c.request.url == GRAPHQL_URL]
    assert len(graphql_calls) == 1
    assert outcome.slots_checked == 3


@responses.activate
def test_stops_starting_new_request_groups_when_told_to(tmp_path: Path) -> None:
    """종료 시각이 임박하면 남은 그룹을 시작하지 않는다.

    한 회차가 모든 그룹을 끝까지 돌면 대상이 많을 때 연결 실행 예산을 다 먹는다.
    """
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    entry = monitor_entry(
        targets=[
            {"date": "2026-08-29", "times": ["12:30", "14:30"]},
            {"date": "2026-08-30", "times": ["12:30"]},
        ]
    )
    config = write_config(tmp_path, [entry])
    state = State()
    calls = {"n": 0}

    def should_continue() -> bool:
        calls["n"] += 1
        return calls["n"] <= 1  # 첫 그룹만 허용

    clients = make_clients()
    notifier = Notifier(NtfyConfig(topic=TOPIC))
    try:
        outcome = check_once(
            config, state, clients=clients, notifier=notifier, now=NOW,
            should_continue=should_continue,
        )
    finally:
        clients.close()
        notifier.close()

    graphql = [c for c in responses.calls if c.request.url == GRAPHQL_URL]
    assert len(graphql) == 1, "두 번째 그룹은 요청조차 하지 않아야 한다"
    assert outcome.slots_checked == 2
    assert outcome.slots_skipped == 1
    assert "event:2026-08-30:12:30" not in state.slots, "건너뛴 회차는 상태를 만들지 않는다"


@responses.activate
def test_skipped_slots_are_not_counted_as_failures(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    entry = monitor_entry(
        targets=[
            {"date": "2026-08-29", "times": ["14:30"]},
            {"date": "2026-08-30", "times": ["14:30"]},
        ]
    )
    clients = make_clients()
    notifier = Notifier(NtfyConfig(topic=TOPIC))
    try:
        outcome = check_once(
            write_config(tmp_path, [entry]), State(), clients=clients, notifier=notifier,
            now=NOW, should_continue=lambda: False,
        )
    finally:
        clients.close()
        notifier.close()

    assert (outcome.slots_checked, outcome.slots_failed, outcome.slots_skipped) == (0, 0, 2)
    assert len(responses.calls) == 0


@responses.activate
def test_no_limit_when_should_continue_is_absent(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    entry = monitor_entry(
        targets=[
            {"date": "2026-08-29", "times": ["14:30"]},
            {"date": "2026-08-30", "times": ["14:30"]},
        ]
    )
    outcome = run(write_config(tmp_path, [entry]), State())
    assert outcome.slots_checked == 2
    assert outcome.slots_skipped == 0


@responses.activate
def test_outcome_reports_active_counts(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=0))
    entries = [monitor_entry(), monitor_entry(id="off", enabled=False)]

    outcome = run(write_config(tmp_path, entries), State())

    assert (outcome.monitors_active, outcome.slots_active) == (1, 1)


@responses.activate
def test_expired_monitor_is_skipped_entirely(tmp_path: Path) -> None:
    entry = monitor_entry(expires_at="2026-07-01T00:00:00+09:00")

    outcome = run(write_config(tmp_path, [entry]), State())

    assert (outcome.monitors_active, outcome.slots_checked) == (0, 0)
    assert len(responses.calls) == 0


# --- Heartbeat ------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "last_sent", "expected"),
    [
        (6, None, False),
        (7, None, True),
        (14, None, True),
        (7, "2026-07-28", False),
        (7, "2026-07-27", True),
    ],
)
def test_heartbeat_is_sent_once_a_day_after_seven(
    hour: int, last_sent: str | None, expected: bool
) -> None:
    now = datetime(2026, 7, 28, hour, 0, tzinfo=KST)
    previous = date_type.fromisoformat(last_sent) if last_sent else None
    assert should_send_heartbeat(previous, now) is expected


@responses.activate
def test_no_heartbeat_before_the_configured_hour(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    run(write_config(tmp_path, [monitor_entry()]), state := State(), now=NOW)
    assert state.heartbeat_last_sent is None
    assert ntfy_calls() == []


@responses.activate
def test_heartbeat_is_sent_and_recorded(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    responses.add(responses.POST, NTFY_URL, json={})
    state = State()

    run(write_config(tmp_path, [monitor_entry()]), state, now=HEARTBEAT_NOW)

    assert state.heartbeat_last_sent == HEARTBEAT_NOW.date()
    body = (ntfy_calls()[0].request.body or b"").decode("utf-8")
    assert "활성 모니터 수: 1" in body
    assert "활성 회차 수: 1" in body


@responses.activate
def test_failed_heartbeat_is_not_recorded_as_sent(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    responses.add(responses.POST, NTFY_URL, body=requests.Timeout("t"))

    run(write_config(tmp_path, [monitor_entry()]), state := State(), now=HEARTBEAT_NOW)

    assert state.heartbeat_last_sent is None


@responses.activate
def test_heartbeat_is_not_repeated_within_the_same_day(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    responses.add(responses.POST, NTFY_URL, json={})
    config = write_config(tmp_path, [monitor_entry()])
    state = State()

    run(config, state, now=HEARTBEAT_NOW)
    responses.add(responses.POST, GRAPHQL_URL, json=payload())
    run(config, state, now=HEARTBEAT_NOW)

    assert len(ntfy_calls()) == 1


@responses.activate
def test_heartbeat_is_skipped_when_nothing_is_active(tmp_path: Path) -> None:
    entry = monitor_entry(expires_at="2026-07-01T00:00:00+09:00")

    run(write_config(tmp_path, [entry]), state := State(), now=HEARTBEAT_NOW)

    assert state.heartbeat_last_sent is None
    assert ntfy_calls() == []


# --- 상태 키 ------------------------------------------------------------


@responses.activate
def test_each_time_gets_an_independent_state_key(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json=payload(remaining_at_1430=1))
    responses.add(responses.POST, NTFY_URL, json={})
    entry = monitor_entry(targets=[{"date": "2026-08-29", "times": ["12:30", "14:30"]}])

    run(write_config(tmp_path, [entry]), state := State())

    sold_out = slot_key("event", date_type(2026, 8, 29), time_type(12, 30))
    available = slot_key("event", date_type(2026, 8, 29), time_type(14, 30))
    assert state.slots[sold_out].status == "sold_out"
    assert state.slots[available].status == "available"


# --- 야놀자 옵션 ------------------------------------------------------------


@responses.activate
def test_yanolja_sold_out_variant_is_recorded_without_notification(tmp_path: Path) -> None:
    add_page(yanolja_page())
    state = State()

    outcome = run(write_config(tmp_path, [yanolja_entry()]), state)

    slot = state.slots[variant_key("vivaldi", PREMIUM_V300)]
    assert (slot.status, slot.remaining) == ("sold_out", 0)
    assert slot.fingerprint == "yanolja/10374449"
    assert ntfy_calls() == []
    assert (outcome.slots_checked, outcome.slots_failed, outcome.notifications_sent) == (1, 0, 0)


@responses.activate
def test_yanolja_variant_on_sale_notifies_without_a_quantity_line(tmp_path: Path) -> None:
    """수량 필드는 재고가 아니므로 알림에 숫자를 적지 않는다. 제목에는 옵션명이 들어간다."""
    add_page(yanolja_page({PREMIUM_V300: "IN_SALE"}))
    responses.add(responses.POST, NTFY_URL, json={})
    state = State()

    outcome = run(write_config(tmp_path, [yanolja_entry()]), state)

    assert outcome.notifications_sent == 1
    slot = state.slots[variant_key("vivaldi", PREMIUM_V300)]
    assert (slot.status, slot.remaining, slot.last_notified_remaining) == ("available", 1, 1)
    (call,) = ntfy_calls()
    assert "V300락커(1~2인용)+프리미엄혜택" in decode_title(call.request.headers["Title"])
    assert call.request.headers["Click"] == YANOLJA_URL
    body = (call.request.body or b"").decode("utf-8")
    assert "잔여 수량" not in body
    assert "상태: 판매 중(IN_SALE)" in body


@responses.activate
def test_yanolja_reopen_notifies_once(tmp_path: Path) -> None:
    config = write_config(tmp_path, [yanolja_entry()])
    state = State()
    add_page(yanolja_page())
    assert run(config, state).notifications_sent == 0

    responses.reset()
    add_page(yanolja_page({PREMIUM_V300: "IN_SALE"}))
    responses.add(responses.POST, NTFY_URL, json={})
    assert run(config, state).notifications_sent == 1
    assert run(config, state).notifications_sent == 0, "같은 상태가 이어지면 다시 알리지 않는다"


@responses.activate
def test_missing_variant_is_unknown_not_sold_out(tmp_path: Path) -> None:
    add_page(yanolja_page())

    outcome = run(write_config(tmp_path, [yanolja_entry(variants=[999])]), state := State())

    slot = state.slots[variant_key("vivaldi", 999)]
    assert slot.status == "unknown"
    assert slot.last_error == "variant_not_found"
    assert outcome.slots_failed == 1


@responses.activate
def test_yanolja_fetch_failure_preserves_the_previous_state(tmp_path: Path) -> None:
    """Cloudflare 챌린지·대기열 페이지는 조회 실패다. 매진으로 덮어쓰면 안 된다."""
    config = write_config(tmp_path, [yanolja_entry()])
    state = State()
    add_page(yanolja_page())
    run(config, state)

    responses.reset()
    add_page("<html><body>일시적으로 서비스를 이용하실 수 없습니다.</body></html>")
    outcome = run(config, state)

    slot = state.slots[variant_key("vivaldi", PREMIUM_V300)]
    assert (slot.status, slot.remaining) == ("sold_out", 0)
    assert slot.consecutive_errors == 1
    assert slot.last_error == "malformed_response"
    assert slot.sale_end_date == date_type(2026, 11, 8), "실패가 알고 있던 끝을 지우면 안 된다"
    assert (outcome.slots_checked, outcome.slots_failed) == (1, 1)


@responses.activate
def test_yanolja_check_records_the_variant_sale_end_date(tmp_path: Path) -> None:
    """설정에 expires_at이 없어도 끝을 알 수 있게, 페이지의 판매 종료일을 상태에 남긴다."""
    add_page(yanolja_page())
    entry = yanolja_entry()
    del entry["expires_at"]

    run(write_config(tmp_path, [entry]), state := State())

    assert state.slots[variant_key("vivaldi", PREMIUM_V300)].sale_end_date == date_type(2026, 11, 8)


@responses.activate
def test_variant_on_sale_past_its_sale_end_is_not_notified_on_the_first_check(
    tmp_path: Path,
) -> None:
    """첫 조회 전에는 끝을 몰라 조회한다. 조회해 보니 이미 끝났으면 판매 중이라고 나와도
    알리지 않는다. 네이버가 재고를 돌려줘도 이미 시작된 회차는 알리지 않는 것과 같다.
    """
    add_page(yanolja_page({PREMIUM_V300: "IN_SALE"}))
    entry = yanolja_entry()
    del entry["expires_at"]
    now = datetime(2026, 11, 8, 23, 59, tzinfo=KST)
    state = State(heartbeat_last_sent=now.date())

    outcome = run(write_config(tmp_path, [entry]), state, now)

    slot = state.slots[variant_key("vivaldi", PREMIUM_V300)]
    assert (slot.status, slot.remaining) == ("sold_out", 0)
    assert slot.sale_end_date == date_type(2026, 11, 8)
    assert ntfy_calls() == []
    assert outcome.notifications_sent == 0


@responses.activate
def test_variant_past_its_recorded_sale_end_is_not_fetched(tmp_path: Path) -> None:
    entry = yanolja_entry()
    del entry["expires_at"]
    ended = SlotState(
        status="sold_out",
        remaining=0,
        last_checked_at=NOW,
        last_changed_at=NOW,
        last_notified_remaining=None,
        consecutive_errors=0,
        last_error=None,
        fingerprint="yanolja/10374449",
        sale_end_date=date_type(2026, 7, 27),
    )
    state = State(slots={variant_key("vivaldi", PREMIUM_V300): ended})

    outcome = run(write_config(tmp_path, [entry]), state)

    assert outcome.slots_active == 0
    assert len(responses.calls) == 0


@responses.activate
def test_sale_end_recorded_for_another_product_does_not_end_the_variant(tmp_path: Path) -> None:
    """같은 id로 URL만 바꾸면 상태 키가 같아도 지난 상품의 끝이다. 그 끝으로 거르면 조회를
    하지 않아 상태 초기화에도 닿지 못하고 감시가 조용히 꺼진다.
    """
    add_page(yanolja_page())
    entry = yanolja_entry()
    del entry["expires_at"]
    other_product = SlotState(
        status="sold_out",
        remaining=0,
        last_checked_at=NOW,
        last_changed_at=NOW,
        last_notified_remaining=None,
        consecutive_errors=0,
        last_error=None,
        fingerprint="yanolja/1",
        sale_end_date=date_type(2026, 7, 27),
    )
    state = State(slots={variant_key("vivaldi", PREMIUM_V300): other_product})

    outcome = run(write_config(tmp_path, [entry]), state)

    assert outcome.slots_active == 1
    slot = state.slots[variant_key("vivaldi", PREMIUM_V300)]
    assert (slot.fingerprint, slot.sale_end_date) == ("yanolja/10374449", date_type(2026, 11, 8))


@responses.activate
def test_one_failing_provider_does_not_stop_the_other(tmp_path: Path) -> None:
    responses.add(responses.POST, GRAPHQL_URL, json={}, status=500)
    add_page(yanolja_page({PREMIUM_V300: "IN_SALE"}))
    responses.add(responses.POST, NTFY_URL, json={})

    outcome = run(write_config(tmp_path, [monitor_entry(), yanolja_entry()]), state := State())

    assert (outcome.slots_checked, outcome.slots_failed, outcome.notifications_sent) == (2, 1, 1)
    assert state.slots["event:2026-08-29:14:30"].status == "unknown"
    assert state.slots[variant_key("vivaldi", PREMIUM_V300)].status == "available"


@responses.activate
def test_two_monitors_on_the_same_product_share_one_page_fetch(tmp_path: Path) -> None:
    add_page(yanolja_page())
    entries = [
        yanolja_entry(id="a", variants=[15375322]),
        yanolja_entry(id="b", variants=[15375323]),
    ]

    outcome = run(write_config(tmp_path, entries), state := State())

    assert len([c for c in responses.calls if c.request.url == PAGE_URL]) == 1
    assert outcome.slots_checked == 2
    assert set(state.slots) == {"a:variant:15375322", "b:variant:15375323"}


# --- maxerve 발렛 ------------------------------------------------------------

VALET_DATE = date_type(2026, 12, 24)
VALET_KEY = valet_key("icn-valet", VALET_DATE)


def valet_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "icn-valet",
        "name": "인천공항 T1 발렛",
        "enabled": True,
        "url": RESERVE_URL,
        "targets": [{"date": "2026-12-24", "times": ["17:00"]}],
    }
    entry.update(overrides)
    return entry


def entry_dates(*days: str) -> dict[str, Any]:
    """입차일만 바꾼 `valet_entry` 덮어쓰기 값. 입차 시각은 모두 17:00이다."""
    return {"targets": [{"date": day, "times": ["17:00"]} for day in days]}


def add_reserve_page(status: int = 200) -> None:
    body = (FIXTURES / "maxerve_reserve.html").read_text(encoding="utf-8")
    responses.add(
        responses.GET,
        RESERVE_URL,
        body=body if status == 200 else "error",
        status=status,
        content_type="text/html; charset=utf-8",
    )


def add_count(body: str, *, day: str | None = None, status: int = 200) -> None:
    """`day`를 주면 그 입차일 요청에만 응답한다."""
    match = [matchers.urlencoded_params_matcher({"u_date": day, "v_type": "D"})] if day else []
    responses.add(responses.POST, COUNT_URL, body=body, status=status, match=match)


def count_calls() -> list[Any]:
    return [call for call in responses.calls if call.request.url == COUNT_URL]


@responses.activate
def test_valet_full_date_is_recorded_as_sold_out(tmp_path: Path) -> None:
    add_reserve_page()
    add_count("700")
    state = State()

    outcome = run(write_config(tmp_path, [valet_entry()]), state)

    slot = state.slots[VALET_KEY]
    assert (slot.status, slot.remaining) == ("sold_out", 0)
    assert slot.fingerprint == "maxerve/reserve"
    assert ntfy_calls() == []
    assert (outcome.slots_checked, outcome.slots_failed, outcome.notifications_sent) == (1, 0, 0)


@responses.activate
def test_valet_opening_notifies_with_remaining_and_counts(tmp_path: Path) -> None:
    add_reserve_page()
    add_count("699")
    responses.add(responses.POST, NTFY_URL, json={})
    state = State()

    outcome = run(write_config(tmp_path, [valet_entry()]), state)

    assert outcome.notifications_sent == 1
    (call,) = ntfy_calls()
    assert decode_title(call.request.headers["Title"]) == (
        "[인천공항 T1 발렛] 예약 가능 — 2026-12-24 일반 주차대행"
    )
    assert call.request.headers["Click"] == RESERVE_URL
    body = (call.request.body or b"").decode("utf-8")
    assert "잔여 수량: 1" in body
    assert "예약 현황: 699/700" in body
    assert state.slots[VALET_KEY].last_notified_remaining == 1


@responses.activate
def test_valet_uses_the_capacity_for_the_entry_date(tmp_path: Path) -> None:
    """2027년 1~2월은 정원이 300이다. 기본 700으로 계산하면 400석 잔여로 오알림한다."""
    add_reserve_page()
    add_count("300")

    run(write_config(tmp_path, [valet_entry(**entry_dates("2027-01-15"))]), state := State())

    slot = state.slots[valet_key("icn-valet", date_type(2027, 1, 15))]
    assert (slot.status, slot.remaining) == ("sold_out", 0)
    assert ntfy_calls() == []


@responses.activate
def test_valet_reopen_notifies_once(tmp_path: Path) -> None:
    config = write_config(tmp_path, [valet_entry()])
    state = State()
    add_reserve_page()
    add_count("700")
    assert run(config, state).notifications_sent == 0

    responses.reset()
    add_reserve_page()
    add_count("699")
    responses.add(responses.POST, NTFY_URL, json={})
    assert run(config, state).notifications_sent == 1
    assert run(config, state).notifications_sent == 0, "같은 잔여가 이어지면 다시 알리지 않는다"


@responses.activate
def test_valet_non_integer_count_is_unknown_not_available(tmp_path: Path) -> None:
    """사이트 JS처럼 0건으로 읽으면 '700석 잔여' 오알림이 난다."""
    add_reserve_page()
    add_count("<html>오류</html>")

    outcome = run(write_config(tmp_path, [valet_entry()]), state := State())

    slot = state.slots[VALET_KEY]
    assert slot.status == "unknown"
    assert slot.last_error == "malformed_response"
    assert ntfy_calls() == []
    assert outcome.slots_failed == 1


@responses.activate
def test_valet_page_failure_fails_every_date_and_skips_count_requests(tmp_path: Path) -> None:
    add_reserve_page(status=500)
    entry = valet_entry(**entry_dates("2026-12-24", "2026-12-31"))

    outcome = run(write_config(tmp_path, [entry]), state := State())

    assert (outcome.slots_checked, outcome.slots_failed) == (2, 2)
    dates = (VALET_DATE, date_type(2026, 12, 31))
    assert {state.slots[valet_key("icn-valet", d)].last_error for d in dates} == {"http_error"}
    assert count_calls() == []


@responses.activate
def test_valet_count_failure_for_one_date_keeps_the_other(tmp_path: Path) -> None:
    add_reserve_page()
    add_count("error", day="2026-12-24", status=500)
    add_count("700", day="2026-12-31")
    entry = valet_entry(**entry_dates("2026-12-24", "2026-12-31"))

    outcome = run(write_config(tmp_path, [entry]), state := State())

    failed = state.slots[VALET_KEY]
    assert (failed.status, failed.last_error) == ("unknown", "http_error")
    assert state.slots[valet_key("icn-valet", date_type(2026, 12, 31))].status == "sold_out"
    assert (outcome.slots_checked, outcome.slots_failed) == (2, 1)


@responses.activate
def test_valet_notifies_a_date_before_counting_the_next_one(tmp_path: Path) -> None:
    """뒤 입차일 건수 조회가 재시도로 길어져도 앞 입차일의 빈자리 알림은 기다리지 않는다."""
    add_reserve_page()
    add_count("699", day="2026-12-24")
    add_count("700", day="2026-12-31")
    responses.add(responses.POST, NTFY_URL, json={})
    entry = valet_entry(**entry_dates("2026-12-24", "2026-12-31"))

    run(write_config(tmp_path, [entry]), State())

    order = [
        "ntfy" if call.request.url.startswith(DEFAULT_SERVER_URL) else call.request.url
        for call in responses.calls
    ]
    assert order == [RESERVE_URL, COUNT_URL, "ntfy", COUNT_URL]


@responses.activate
def test_valet_checks_the_deadline_before_each_date(tmp_path: Path) -> None:
    """입차일이 한 묶음이라도 건수 조회 전마다 종료 시각을 본다.

    남은 입차일은 상태를 만들지 않는다.
    """
    add_reserve_page()
    add_count("700", day="2026-12-24")
    entry = valet_entry(**entry_dates("2026-12-24", "2026-12-31"))
    state = State()

    clients = make_clients()
    notifier = Notifier(NtfyConfig(topic=TOPIC))
    try:
        outcome = check_once(
            write_config(tmp_path, [entry]), state, clients=clients, notifier=notifier,
            now=NOW, should_continue=lambda: len(count_calls()) < 1,
        )
    finally:
        clients.close()
        notifier.close()

    assert len(count_calls()) == 1, "두 번째 입차일은 요청조차 하지 않아야 한다"
    assert (outcome.slots_checked, outcome.slots_skipped) == (1, 1)
    assert valet_key("icn-valet", date_type(2026, 12, 31)) not in state.slots


@responses.activate
def test_valet_overbooked_date_is_sold_out_not_negative(tmp_path: Path) -> None:
    add_reserve_page()
    add_count("701")

    run(write_config(tmp_path, [valet_entry()]), state := State())

    slot = state.slots[VALET_KEY]
    assert (slot.status, slot.remaining) == ("sold_out", 0)


@responses.activate
def test_same_valet_date_in_two_monitors_posts_once(tmp_path: Path) -> None:
    add_reserve_page()
    add_count("700")
    entries = [valet_entry(id="a"), valet_entry(id="b")]

    outcome = run(write_config(tmp_path, entries), state := State())

    assert len(count_calls()) == 1
    assert len([c for c in responses.calls if c.request.url == RESERVE_URL]) == 1
    assert outcome.slots_checked == 2
    assert set(state.slots) == {"a:valet:2026-12-24", "b:valet:2026-12-24"}


@responses.activate
def test_valet_failure_preserves_the_previous_state(tmp_path: Path) -> None:
    config = write_config(tmp_path, [valet_entry()])
    state = State()
    add_reserve_page()
    add_count("699")
    responses.add(responses.POST, NTFY_URL, json={})
    run(config, state)

    responses.reset()
    add_reserve_page()
    add_count("오류")
    run(config, state)

    slot = state.slots[VALET_KEY]
    assert (slot.status, slot.remaining) == ("available", 1)
    assert (slot.consecutive_errors, slot.last_error) == (1, "malformed_response")
