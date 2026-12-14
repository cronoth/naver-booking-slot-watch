"""maxerve 발렛 예약 페이지의 정원 규칙·예약 건수 파싱과 HTTP 클라이언트."""

from datetime import date
from pathlib import Path

import pytest
import responses

from booking_slot_watch.maxerve import (
    COUNT_URL,
    RESERVE_URL,
    CapacityOverride,
    MaxerveApiError,
    MaxerveClient,
    parse_booked_count,
    parse_capacity_rule,
)

FIXTURES = Path(__file__).parent / "fixtures"
DEFAULT_CNT = "var cnt = 700;"


def fixture_html() -> str:
    return (FIXTURES / "maxerve_reserve.html").read_text(encoding="utf-8")


def client() -> MaxerveClient:
    return MaxerveClient(sleep=lambda _: None)


def assert_malformed(html: str) -> None:
    with pytest.raises(MaxerveApiError) as excinfo:
        parse_capacity_rule(html)
    assert excinfo.value.kind == "malformed_response"


# --- 정원 규칙 (순수 함수) ------------------------------------------------


def test_parses_capacity_rule_from_real_page() -> None:
    rule = parse_capacity_rule(fixture_html())

    assert rule.default == 700
    assert rule.overrides == (CapacityOverride(date(2027, 1, 1), date(2027, 2, 28), 300),)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (date(2026, 12, 24), 700),
        (date(2026, 12, 31), 700),
        (date(2027, 1, 1), 300),
        (date(2027, 2, 28), 300),
        (date(2027, 3, 1), 700),
    ],
)
def test_capacity_for_applies_override_ranges_inclusively(target: date, expected: int) -> None:
    assert parse_capacity_rule(fixture_html()).capacity_for(target) == expected


def test_missing_default_cnt_is_malformed() -> None:
    html = fixture_html()
    assert DEFAULT_CNT in html
    assert_malformed(html.replace(DEFAULT_CNT, ""))


def test_duplicated_default_cnt_is_malformed() -> None:
    html = fixture_html()
    assert_malformed(html.replace(DEFAULT_CNT, DEFAULT_CNT + "\n" + DEFAULT_CNT))


@pytest.mark.parametrize(
    "rule",
    [
        "if (holiday) cnt = 500;",
        "cnt -= 200;",
        "cnt += 100;",
        "cnt = cnt - 200;",
        "cnt = (500);",
        'cnt = "500";',
        "cnt = holidayCnt;",
        "cnt++;",
        "--cnt;",
    ],
)
def test_unrecognised_cnt_assignment_is_malformed(rule: str) -> None:
    """이해하지 못한 정원 규칙이 생기면 기본 정원을 조용히 쓰지 않는다."""
    html = fixture_html()
    assert_malformed(html.replace(DEFAULT_CNT, DEFAULT_CNT + "\n" + rule))


OVERRIDE_TEMPLATE = (
    'if (post_use_date >= "{start}" && post_use_date <= "{end}") {{\n'
    "                    cnt = {cnt};\n"
    "                }}"
)


def test_overlapping_override_ranges_are_malformed() -> None:
    """`if`가 연달아 실행되면 마지막 규칙이, `else if`면 첫 규칙이 이긴다. 구분할 수 없다."""
    extra = OVERRIDE_TEMPLATE.format(start="2027-02-01", end="2027-03-31", cnt=100)
    assert_malformed(fixture_html().replace(DEFAULT_CNT, DEFAULT_CNT + "\n" + extra))


def test_separate_override_ranges_each_apply() -> None:
    extra = OVERRIDE_TEMPLATE.format(start="2027-03-01", end="2027-03-31", cnt=100)
    rule = parse_capacity_rule(fixture_html().replace(DEFAULT_CNT, DEFAULT_CNT + "\n" + extra))

    assert rule.capacity_for(date(2027, 2, 28)) == 300
    assert rule.capacity_for(date(2027, 3, 15)) == 100
    assert rule.capacity_for(date(2027, 4, 1)) == 700


def test_page_without_the_capacity_script_is_malformed() -> None:
    """대기열·오류 페이지가 여기로 온다. 정원을 지어내면 안 된다."""
    assert_malformed("<html><body>서비스 점검 중입니다.</body></html>")


# --- 예약 건수 (순수 함수) ------------------------------------------------


@pytest.mark.parametrize(("body", "expected"), [("700", 700), (" 700\r\n", 700), ("0", 0)])
def test_booked_count_parses_integer_bodies(body: str, expected: int) -> None:
    assert parse_booked_count(body) == expected


@pytest.mark.parametrize("body", ["", "<html>오류</html>", "-1", "700.0", "seven"])
def test_booked_count_rejects_non_integer_bodies(body: str) -> None:
    """사이트 JS는 숫자가 아니면 0건(=빈자리)으로 읽는다. 여기서는 조회 실패다."""
    with pytest.raises(MaxerveApiError) as excinfo:
        parse_booked_count(body)
    assert excinfo.value.kind == "malformed_response"


# --- HTTP 클라이언트 ------------------------------------------------------


@responses.activate
def test_fetch_booked_count_posts_date_and_normal_valet_type() -> None:
    responses.add(responses.POST, COUNT_URL, body="699")

    assert client().fetch_booked_count(date(2026, 12, 24)) == 699

    (call,) = responses.calls
    assert call.request.body == "u_date=2026-12-24&v_type=D"
    assert "Mozilla/5.0" in call.request.headers["User-Agent"]


@responses.activate
def test_fetch_capacity_rule_gets_the_reserve_page() -> None:
    responses.add(responses.GET, RESERVE_URL, body=fixture_html())

    assert client().fetch_capacity_rule().default == 700

    (call,) = responses.calls
    assert call.request.url == RESERVE_URL


@responses.activate
def test_http_500_is_retried_then_raised_as_http_error() -> None:
    responses.add(responses.POST, COUNT_URL, body="error", status=500)

    with pytest.raises(MaxerveApiError) as excinfo:
        client().fetch_booked_count(date(2026, 12, 24))

    assert excinfo.value.kind == "http_error"
    assert len(responses.calls) == 3
