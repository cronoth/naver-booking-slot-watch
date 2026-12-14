import json
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from booking_slot_watch.config import (
    ConfigError,
    active_monitors,
    group_requests,
    known_sale_ends,
    load_config,
    parse_booking_url,
    parse_monitor_url,
    target_count,
)
from booking_slot_watch.models import (
    BookingIdentifiers,
    Config,
    MaxerveValet,
    MonitorConfig,
    ScheduleRequest,
    SlotTarget,
    ValetRequest,
    VariantRequest,
    YanoljaProduct,
)
from booking_slot_watch.state import SlotState, State, variant_key

KST = ZoneInfo("Asia/Seoul")
REPO_ROOT = Path(__file__).resolve().parents[1]

VALID_URL = (
    "https://m.booking.naver.com/booking/12/bizes/472710/items/7804183"
    "?area=ple&lang=ko&startDateTime=2026-08-29T00%3A00%3A00%2B09%3A00&tab=book&theme=place"
)
YANOLJA_URL = "https://leisure-web.yanolja.com/leisure/10374449"
VALET_URL = "https://maxerve-mparking.com/reserve/"


def valet_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "icn-valet",
        "name": "인천공항 T1 발렛",
        "enabled": True,
        "url": VALET_URL,
        "targets": [
            {"date": "2026-12-24", "times": ["17:00"]},
            {"date": "2026-12-31", "times": ["10:00"]},
        ],
    }
    base.update(overrides)
    return base


def yanolja_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "vivaldi-premium",
        "name": "비발디 프리미엄",
        "enabled": True,
        "url": YANOLJA_URL,
        "variants": [15375322, 15375323],
        "expires_at": "2026-11-08T23:59:00+09:00",
    }
    base.update(overrides)
    return base


def monitor_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "event-20260829",
        "name": "8월 29일 예약",
        "enabled": True,
        "url": VALID_URL,
        "targets": [{"date": "2026-08-29", "times": ["11:00", "14:00"]}],
        "expires_at": "2026-08-29T17:00:00+09:00",
    }
    base.update(overrides)
    return base


def active_at(config: Config, now: datetime) -> tuple[MonitorConfig, ...]:
    """야놀자 판매 종료일을 아직 하나도 모르는(첫 조회 전) 상태의 활성 모니터."""
    return active_monitors(config, now, sale_ends={})


def write_config(tmp_path: Path, **overrides: Any) -> Path:
    payload: dict[str, Any] = {"version": 1, "monitors": [monitor_dict()]}
    payload.update(overrides)
    path = tmp_path / "monitors.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


# --- URL 파싱 -------------------------------------------------------------


def test_parses_identifiers_from_booking_url() -> None:
    identifiers = parse_booking_url(VALID_URL)
    assert identifiers.business_type_id == 12
    assert identifiers.business_id == "472710"
    assert identifiers.biz_item_id == "7804183"


def test_parses_booking_url_without_query_string() -> None:
    identifiers = parse_booking_url("https://m.booking.naver.com/booking/6/bizes/333/items/444")
    assert identifiers.business_type_id == 6
    assert identifiers.business_id == "333"
    assert identifiers.biz_item_id == "444"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/booking/12/bizes/472710/items/7804183",
        "https://m.booking.naver.com/booking/12/bizes/472710",
        "https://m.booking.naver.com/graphql",
        "https://m.booking.naver.com/booking/ab/bizes/472710/items/7804183",
        "not-a-url",
    ],
)
def test_rejects_url_that_is_not_a_naver_booking_item(url: str) -> None:
    with pytest.raises(ConfigError):
        parse_booking_url(url)


def test_naver_url_parses_to_booking_identifiers() -> None:
    assert isinstance(parse_monitor_url(VALID_URL), BookingIdentifiers)


def test_parses_product_id_from_yanolja_url() -> None:
    assert parse_monitor_url(YANOLJA_URL) == YanoljaProduct(product_id=10374449)


def test_parses_yanolja_url_with_query_string() -> None:
    assert parse_monitor_url(f"{YANOLJA_URL}?utm_source=share") == YanoljaProduct(
        product_id=10374449
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://leisure-web.yanolja.com/leisure/abc",
        "https://leisure-web.yanolja.com/leisure/",
        "https://leisure-web.yanolja.com/stay/10374449",
        "https://example.com/leisure/10374449",
        "not-a-url",
    ],
)
def test_rejects_url_that_is_neither_naver_nor_yanolja_product(url: str) -> None:
    with pytest.raises(ConfigError):
        parse_monitor_url(url)


# --- 야놀자 모니터 설정 ------------------------------------------------------


def test_loads_yanolja_monitor_with_variants(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_dict()]))
    (monitor,) = config.monitors
    assert monitor.provider == "yanolja"
    assert monitor.identifiers == YanoljaProduct(product_id=10374449)
    assert monitor.variants == (15375322, 15375323)
    assert monitor.targets == ()


def test_naver_monitor_has_no_variants(tmp_path: Path) -> None:
    (monitor,) = load_config(write_config(tmp_path)).monitors
    assert monitor.provider == "naver"
    assert monitor.variants == ()


def test_rejects_yanolja_monitor_with_targets(tmp_path: Path) -> None:
    entry = yanolja_dict(targets=[{"date": "2026-11-01", "times": ["10:00"]}])
    with pytest.raises(ConfigError, match="targets"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_rejects_naver_monitor_with_variants(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="variants"):
        load_config(write_config(tmp_path, monitors=[monitor_dict(variants=[15375322])]))


def test_rejects_enabled_yanolja_monitor_without_variants(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[yanolja_dict(variants=[])]))
    entry = yanolja_dict()
    del entry["variants"]
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_allows_disabled_yanolja_monitor_without_variants(tmp_path: Path) -> None:
    entry = yanolja_dict(enabled=False)
    del entry["variants"]
    (monitor,) = load_config(write_config(tmp_path, monitors=[entry])).monitors
    assert monitor.variants == ()


@pytest.mark.parametrize("bad", ["15375322", 0, -1, 1.5, True, None])
def test_rejects_variant_ids_that_are_not_positive_integers(tmp_path: Path, bad: Any) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[yanolja_dict(variants=[bad])]))


def test_rejects_variants_that_are_not_a_list(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[yanolja_dict(variants=15375322)]))


def test_rejects_duplicate_variant_ids(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[yanolja_dict(variants=[1, 2, 1])]))


def test_yanolja_monitor_does_not_need_expires_at(tmp_path: Path) -> None:
    """끝은 상품 페이지의 옵션별 판매 종료일에서 자동으로 정해진다."""
    entry = yanolja_dict()
    del entry["expires_at"]
    (monitor,) = load_config(write_config(tmp_path, monitors=[entry])).monitors
    assert monitor.expires_at is None


def test_allows_disabled_yanolja_monitor_without_expires_at(tmp_path: Path) -> None:
    entry = yanolja_dict(enabled=False)
    del entry["expires_at"]
    (monitor,) = load_config(write_config(tmp_path, monitors=[entry])).monitors
    assert monitor.expires_at is None


def test_rejects_yanolja_threshold_other_than_one(tmp_path: Path) -> None:
    """판매 상태만 감시하므로 remaining은 0 또는 1이다. 2 이상이면 알림이 영원히 안 간다."""
    entry = yanolja_dict(notify_when_remaining_at_least=2)
    with pytest.raises(ConfigError, match="notify_when_remaining_at_least"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_root_default_threshold_above_one_is_rejected_for_yanolja(tmp_path: Path) -> None:
    path = write_config(
        tmp_path, defaults={"notify_when_remaining_at_least": 2}, monitors=[yanolja_dict()]
    )
    with pytest.raises(ConfigError, match="notify_when_remaining_at_least"):
        load_config(path)


def test_naver_threshold_above_one_is_still_allowed(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(notify_when_remaining_at_least=2)])
    assert load_config(path).monitors[0].threshold == 2


def test_target_count_sums_times_and_variants(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[monitor_dict(), yanolja_dict()]))
    naver, yanolja = config.monitors
    assert target_count(naver) == 2
    assert target_count(yanolja) == 2


# --- maxerve 발렛 모니터 설정 -------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        VALET_URL,
        "https://maxerve-mparking.com/reserve",
        "https://www.maxerve-mparking.com/reserve/",
    ],
)
def test_maxerve_reserve_url_parses_to_maxerve_valet(url: str) -> None:
    assert parse_monitor_url(url) == MaxerveValet()


@pytest.mark.parametrize(
    "url",
    [
        "https://maxerve-mparking.com/",
        "https://maxerve-mparking.com/reserve/usedate_check.aspx",
    ],
)
def test_rejects_maxerve_url_that_is_not_the_reserve_page(url: str) -> None:
    with pytest.raises(ConfigError):
        parse_monitor_url(url)


def test_loads_maxerve_monitor_with_entry_date_and_time(tmp_path: Path) -> None:
    (monitor,) = load_config(write_config(tmp_path, monitors=[valet_dict()])).monitors
    assert monitor.provider == "maxerve"
    assert monitor.identifiers == MaxerveValet()
    assert monitor.targets == (
        SlotTarget(date=date(2026, 12, 24), times=(time(17, 0),)),
        SlotTarget(date=date(2026, 12, 31), times=(time(10, 0),)),
    )
    assert monitor.variants == ()


def test_maxerve_monitor_does_not_need_expires_at(tmp_path: Path) -> None:
    """입차 시각이 대상마다 끝을 정한다. 네이버 회차 시각과 같다."""
    (monitor,) = load_config(write_config(tmp_path, monitors=[valet_dict()])).monitors
    assert monitor.expires_at is None


def test_rejects_maxerve_target_without_entry_time(tmp_path: Path) -> None:
    """예약 대상은 입차 시각이다. 네이버 회차 시각처럼 생략할 수 없다."""
    entry = valet_dict(targets=[{"date": "2026-12-24"}])
    with pytest.raises(ConfigError, match="times"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_maxerve_targets_have_the_same_shape_as_naver(tmp_path: Path) -> None:
    """같은 개념(날짜 + 끝 시각)은 제공자가 달라도 같은 키로 쓴다."""
    naver = monitor_dict(targets=[{"date": "2026-12-24", "times": ["17:00"]}])
    valet = valet_dict(targets=[{"date": "2026-12-24", "times": ["17:00"]}])
    config = load_config(write_config(tmp_path, monitors=[naver, valet]))
    assert config.monitors[0].targets == config.monitors[1].targets


def test_rejects_maxerve_target_with_more_than_one_entry_time(tmp_path: Path) -> None:
    """입차 시각은 하나뿐이다."""
    entry = valet_dict(targets=[{"date": "2026-12-24", "times": ["10:00", "17:00"]}])
    with pytest.raises(ConfigError, match="하나"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_rejects_singular_time_key(tmp_path: Path) -> None:
    """키는 네이버와 같은 `times`다. `time`은 오타로 보고 거부한다."""
    entry = valet_dict(targets=[{"date": "2026-12-24", "time": "17:00"}])
    with pytest.raises(ConfigError, match="time"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_rejects_old_maxerve_dates_key(tmp_path: Path) -> None:
    entry = valet_dict(dates=["2026-12-24"])
    del entry["targets"]
    with pytest.raises(ConfigError, match="dates"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_rejects_maxerve_monitor_with_variants(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="variants"):
        load_config(write_config(tmp_path, monitors=[valet_dict(variants=[1])]))


def test_rejects_enabled_maxerve_monitor_without_targets(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="targets"):
        load_config(write_config(tmp_path, monitors=[valet_dict(targets=[])]))
    entry = valet_dict()
    del entry["targets"]
    with pytest.raises(ConfigError, match="targets"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_allows_disabled_maxerve_monitor_without_targets(tmp_path: Path) -> None:
    (monitor,) = load_config(
        write_config(tmp_path, monitors=[valet_dict(enabled=False, targets=[])])
    ).monitors
    assert monitor.targets == ()


def test_rejects_duplicate_maxerve_entry_dates(tmp_path: Path) -> None:
    entry = valet_dict(
        targets=[
            {"date": "2026-12-24", "times": ["10:00"]},
            {"date": "2026-12-24", "times": ["17:00"]},
        ]
    )
    with pytest.raises(ConfigError, match="중복"):
        load_config(write_config(tmp_path, monitors=[entry]))


@pytest.mark.parametrize(
    "bad_target",
    [
        {"date": "2026-02-30"},
        {"date": "2026-12-24T17:00"},
        {"date": 20261224},
        {"times": ["17:00"]},
        {"date": "2026-12-24", "times": ["25:00"]},
        {"date": "2026-12-24", "times": ["5:00"]},
        {"date": "2026-12-24", "times": [1700]},
        {"date": "2026-12-24", "times": "17:00"},
        {"date": "2026-12-24", "times": []},
        {"date": "2026-12-24", "times": None},
        "2026-12-24",
    ],
)
def test_rejects_malformed_maxerve_target(tmp_path: Path, bad_target: Any) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[valet_dict(targets=[bad_target])]))


def test_valet_target_is_dropped_at_its_entry_time(tmp_path: Path) -> None:
    """입차 시각 이후 알림은 쓸모없다. 네이버 회차처럼 그 시각에 빠진다."""
    config = load_config(write_config(tmp_path, monitors=[valet_dict()]))

    (monitor,) = active_at(config, datetime(2026, 12, 24, 16, 59, tzinfo=KST))
    assert [target.date for target in monitor.targets] == [date(2026, 12, 24), date(2026, 12, 31)]

    (monitor,) = active_at(config, datetime(2026, 12, 24, 17, 0, tzinfo=KST))
    assert [target.date for target in monitor.targets] == [date(2026, 12, 31)]


def test_maxerve_monitor_is_inactive_after_its_last_entry_time(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[valet_dict()]))
    assert len(active_at(config, datetime(2026, 12, 31, 9, 59, tzinfo=KST))) == 1
    assert active_at(config, datetime(2026, 12, 31, 10, 0, tzinfo=KST)) == ()


def test_maxerve_monitor_still_honours_an_earlier_expires_at(tmp_path: Path) -> None:
    entry = valet_dict(expires_at="2026-12-20T12:00:00+09:00")
    config = load_config(write_config(tmp_path, monitors=[entry]))
    assert len(active_at(config, datetime(2026, 12, 20, 11, 59, tzinfo=KST))) == 1
    assert active_at(config, datetime(2026, 12, 20, 12, 1, tzinfo=KST)) == ()


def test_groups_all_valet_dates_into_one_request_after_other_providers(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            valet_dict(id="v1", targets=[{"date": "2026-12-24", "times": ["17:00"]}]),
            monitor_dict(),
            yanolja_dict(),
            valet_dict(id="v2", targets=[{"date": "2026-12-31", "times": ["10:00"]}]),
        ],
    )
    requests = group_requests(load_config(path).monitors)
    assert [type(r) for r in requests] == [ScheduleRequest, VariantRequest, ValetRequest]
    valet = requests[-1]
    assert isinstance(valet, ValetRequest)
    assert [(m.id, d) for m, d in valet.slots] == [
        ("v1", date(2026, 12, 24)),
        ("v2", date(2026, 12, 31)),
    ]


def test_no_valet_request_without_maxerve_monitors(tmp_path: Path) -> None:
    requests = group_requests(load_config(write_config(tmp_path)).monitors)
    assert not any(isinstance(r, ValetRequest) for r in requests)


def test_target_count_includes_valet_dates(tmp_path: Path) -> None:
    (monitor,) = load_config(write_config(tmp_path, monitors=[valet_dict()])).monitors
    assert target_count(monitor) == 2


# --- 설정 로딩과 기본값 병합 ----------------------------------------------


def test_loads_monitor_with_builtin_defaults(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    assert config.error_alert_threshold == 3
    (monitor,) = config.monitors
    assert monitor.id == "event-20260829"
    assert monitor.threshold == 1
    assert monitor.notify_on_initial_available is True
    assert monitor.notify_on_increase is True
    assert monitor.expires_at == datetime(2026, 8, 29, 17, 0, tzinfo=KST)
    assert monitor.targets == (
        SlotTarget(date=date(2026, 8, 29), times=(time(11, 0), time(14, 0))),
    )


def test_root_defaults_override_builtin_defaults(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        defaults={
            "notify_when_remaining_at_least": 2,
            "notify_on_initial_available": False,
            "notify_on_increase": False,
            "error_alert_threshold": 5,
        },
    )
    config = load_config(path)
    assert config.error_alert_threshold == 5
    (monitor,) = config.monitors
    assert monitor.threshold == 2
    assert monitor.notify_on_initial_available is False
    assert monitor.notify_on_increase is False


def test_monitor_fields_override_root_defaults(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        defaults={"notify_when_remaining_at_least": 2, "notify_on_increase": False},
        monitors=[monitor_dict(notify_when_remaining_at_least=4, notify_on_increase=True)],
    )
    (monitor,) = load_config(path).monitors
    assert monitor.threshold == 4
    assert monitor.notify_on_increase is True


def test_multiple_monitors_are_loaded_independently(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(),
            monitor_dict(
                id="restaurant-20260905",
                name="식당 예약",
                url="https://m.booking.naver.com/booking/6/bizes/333/items/444",
                targets=[
                    {"date": "2026-09-05", "times": ["18:00", "19:00"]},
                    {"date": "2026-09-06", "times": ["18:00"]},
                ],
                expires_at="2026-09-06T18:00:00+09:00",
            ),
        ],
    )
    first, second = load_config(path).monitors
    assert first.identifiers.biz_item_id == "7804183"
    assert second.identifiers.biz_item_id == "444"
    assert len(second.targets) == 2


# --- 유효성 검증 ----------------------------------------------------------


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.json")


def test_rejects_malformed_json(tmp_path: Path) -> None:
    path = tmp_path / "monitors.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_rejects_unsupported_version(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, version=2))


def test_rejects_duplicate_monitor_id(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(), monitor_dict()])
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize("bad_id", ["", "   "])
def test_rejects_blank_monitor_id(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[monitor_dict(id=bad_id)]))


@pytest.mark.parametrize("bad_time", ["11:0", "25:00", "1100", "11:00:00", ""])
def test_rejects_invalid_time_format(tmp_path: Path, bad_time: str) -> None:
    path = write_config(
        tmp_path,
        monitors=[monitor_dict(targets=[{"date": "2026-08-29", "times": [bad_time]}])],
    )
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    "bad_date",
    ["2026-13-01", "20260829", "2026/08/29", "not-a-date", "2026-8-29"],
)
def test_rejects_invalid_date_format(tmp_path: Path, bad_date: str) -> None:
    path = write_config(
        tmp_path,
        monitors=[monitor_dict(targets=[{"date": bad_date, "times": ["11:00"]}])],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_rejects_expires_at_without_timezone_offset(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(expires_at="2026-08-29T17:00:00")])
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize("entry", [monitor_dict(), yanolja_dict()], ids=["naver", "yanolja"])
def test_date_only_expires_at_means_2359_kst(tmp_path: Path, entry: dict[str, Any]) -> None:
    """판매 종료일처럼 날짜만 알 때가 있다. 시각이 없으면 그날 23:59에 끝난다."""
    entry = {**entry, "expires_at": "2026-11-08"}
    (monitor,) = load_config(write_config(tmp_path, monitors=[entry])).monitors
    assert monitor.expires_at == datetime(2026, 11, 8, 23, 59, tzinfo=KST)


def test_date_only_expires_at_ends_a_yanolja_monitor_that_night(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_dict(expires_at="2026-11-08")]))
    assert len(active_at(config, datetime(2026, 11, 8, 23, 58, tzinfo=KST))) == 1
    assert active_at(config, datetime(2026, 11, 9, 0, 0, tzinfo=KST)) == ()


@pytest.mark.parametrize("bad", ["2026-02-30", "2026-11-8", "20261108"])
def test_rejects_malformed_date_only_expires_at(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ConfigError, match="expires_at"):
        load_config(write_config(tmp_path, monitors=[yanolja_dict(expires_at=bad)]))


@pytest.mark.parametrize("threshold", [0, -1])
def test_rejects_threshold_below_one(tmp_path: Path, threshold: int) -> None:
    path = write_config(
        tmp_path,
        monitors=[monitor_dict(notify_when_remaining_at_least=threshold)],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_rejects_enabled_monitor_without_any_slot(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[monitor_dict(targets=[])]))


def test_rejects_enabled_monitor_whose_target_has_no_times(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[monitor_dict(targets=[{"date": "2026-08-29", "times": []}])],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_allows_disabled_monitor_without_targets(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(enabled=False, targets=[])])
    (monitor,) = load_config(path).monitors
    assert monitor.enabled is False
    assert monitor.targets == ()


def test_rejects_duplicate_time_within_one_target(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[monitor_dict(targets=[{"date": "2026-08-29", "times": ["11:00", "11:00"]}])],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_rejects_duplicate_date_within_one_monitor(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(
                targets=[
                    {"date": "2026-08-29", "times": ["11:00"]},
                    {"date": "2026-08-29", "times": ["14:00"]},
                ]
            )
        ],
    )
    with pytest.raises(ConfigError):
        load_config(path)


def test_rejects_non_ascii_url(tmp_path: Path) -> None:
    """HTTP 헤더는 latin-1로 인코딩되므로 non-ASCII URL은 ntfy Click에서 터진다."""
    bad = "https://m.booking.naver.com/booking/12/bizes/1/items/2?theme=플레이스"
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[monitor_dict(url=bad)]))


# --- 알 수 없는 키 거부 ----------------------------------------------------
#
# monitors.json은 사람이 GitHub 웹 편집기로 고치는 주 인터페이스다. 오타를
# 조용히 무시하면 expires_at → expire_at 하나로 만료가 사라져 영구히 돌아간다.


def test_rejects_unknown_root_key(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="monitorss"):
        load_config(write_config(tmp_path, monitorss=[]))


def test_rejects_unknown_defaults_key(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="notify_on_increse"):
        load_config(write_config(tmp_path, defaults={"notify_on_increse": True}))


@pytest.mark.parametrize(
    "bad_key",
    ["expire_at", "notify_on_increse", "notify_when_remaining_atleast", "enable", "junk"],
)
def test_rejects_unknown_monitor_key(tmp_path: Path, bad_key: str) -> None:
    entry = monitor_dict(**{bad_key: "값"})
    with pytest.raises(ConfigError, match=bad_key):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_typo_in_expires_at_does_not_silently_disable_expiry(tmp_path: Path) -> None:
    entry = monitor_dict()
    entry["expire_at"] = entry.pop("expires_at")
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_rejects_unknown_target_key(tmp_path: Path) -> None:
    entry = monitor_dict(
        targets=[{"date": "2026-08-29", "times": ["11:00"], "time": ["12:00"]}]
    )
    with pytest.raises(ConfigError, match="time"):
        load_config(write_config(tmp_path, monitors=[entry]))


def test_accepts_every_documented_monitor_key(tmp_path: Path) -> None:
    entry = monitor_dict(
        notify_when_remaining_at_least=2,
        notify_on_initial_available=False,
        notify_on_increase=False,
    )
    assert load_config(write_config(tmp_path, monitors=[entry])).monitors


def test_rejects_missing_required_monitor_field(tmp_path: Path) -> None:
    incomplete = monitor_dict()
    del incomplete["url"]
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, monitors=[incomplete]))


def test_config_error_message_names_the_monitor(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(notify_when_remaining_at_least=0)])
    with pytest.raises(ConfigError, match="event-20260829"):
        load_config(path)


# --- 활성 대상 계산 -------------------------------------------------------


def test_active_monitors_skips_disabled(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[monitor_dict(enabled=False)]))
    assert active_at(config, datetime(2026, 7, 28, 14, 0, tzinfo=KST)) == ()


#: 만료 판정만 보려고 대상 시각을 만료 시각(17:00) 뒤로 둔 설정.
#: 그러지 않으면 지난 회차 제거만으로도 비활성이 되어 만료 판정을 검증하지 못한다.
LATE_TARGET = [{"date": "2026-08-29", "times": ["23:00"]}]


def test_active_monitors_skips_expired(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[monitor_dict(targets=LATE_TARGET)]))
    assert active_at(config, datetime(2026, 8, 29, 17, 0, 1, tzinfo=KST)) == ()


def test_expires_at_ends_at_that_very_time(tmp_path: Path) -> None:
    """다른 끝(네이버 회차·maxerve 입차 시각·야놀자 판매 종료일)처럼 그 시각이 되면 끝난다."""
    config = load_config(write_config(tmp_path, monitors=[monitor_dict(targets=LATE_TARGET)]))
    assert active_at(config, datetime(2026, 8, 29, 17, 0, tzinfo=KST)) == ()


def test_active_monitors_keeps_monitor_before_expiry(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[monitor_dict(targets=LATE_TARGET)]))
    active = active_at(config, datetime(2026, 8, 29, 16, 59, tzinfo=KST))
    assert [m.id for m in active] == ["event-20260829"]


def test_active_monitors_keeps_monitor_without_expiry(tmp_path: Path) -> None:
    """expires_at이 없으면 대상 날짜가 남아 있는 동안 계속 활성이다."""
    monitor = monitor_dict(targets=[{"date": "2099-06-01", "times": ["11:00"]}])
    del monitor["expires_at"]
    config = load_config(write_config(tmp_path, monitors=[monitor]))
    active = active_at(config, datetime(2099, 1, 1, tzinfo=KST))
    assert [m.id for m in active] == ["event-20260829"]


def test_active_monitors_mixes_active_and_inactive(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(id="expired", expires_at="2026-07-01T00:00:00+09:00"),
            monitor_dict(id="alive", expires_at="2026-12-01T00:00:00+09:00"),
            monitor_dict(id="off", enabled=False),
        ],
    )
    config = load_config(path)
    active = active_at(config, datetime(2026, 7, 28, 14, 0, tzinfo=KST))
    assert [m.id for m in active] == ["alive"]


def test_past_target_dates_are_dropped(tmp_path: Path) -> None:
    """지난 날짜는 예약할 수 없다. 계속 조회하면 empty_schedule 오류만 쌓인다."""
    entry = monitor_dict(
        targets=[
            {"date": "2026-07-20", "times": ["11:00"]},
            {"date": "2026-08-29", "times": ["14:00"]},
        ],
    )
    config = load_config(write_config(tmp_path, monitors=[entry]))

    (monitor,) = active_at(config, datetime(2026, 7, 28, 14, 0, tzinfo=KST))
    assert [target.date for target in monitor.targets] == [date(2026, 8, 29)]


def test_today_is_kept_while_a_target_time_is_still_ahead(tmp_path: Path) -> None:
    entry = monitor_dict(targets=[{"date": "2026-07-28", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    active = active_at(config, datetime(2026, 7, 28, 10, 59, tzinfo=KST))
    assert [t.date for m in active for t in m.targets] == [date(2026, 7, 28)]


def test_past_times_today_are_dropped(tmp_path: Path) -> None:
    """이미 시작된 회차는 예약할 수 없다. 계속 조회하면 쓸 수 없는 알림과 API 호출만 남는다."""
    entry = monitor_dict(targets=[{"date": "2026-07-28", "times": ["11:00", "14:30", "17:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    (monitor,) = active_at(config, datetime(2026, 7, 28, 14, 30, tzinfo=KST))

    times = [t.strftime("%H:%M") for t in monitor.targets[0].times]
    assert times == ["17:00"], "시작 시각과 같으면 이미 지난 것으로 다룬다"


def test_monitor_goes_inactive_when_every_time_today_has_passed(tmp_path: Path) -> None:
    entry = monitor_dict(targets=[{"date": "2026-07-28", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    assert active_at(config, datetime(2026, 7, 28, 23, 0, tzinfo=KST)) == ()


def test_future_dates_ignore_the_current_time_of_day(tmp_path: Path) -> None:
    entry = monitor_dict(targets=[{"date": "2026-07-29", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    (monitor,) = active_at(config, datetime(2026, 7, 28, 23, 0, tzinfo=KST))
    assert [t.strftime("%H:%M") for t in monitor.targets[0].times] == ["11:00"]


def test_past_time_filtering_uses_korean_time(tmp_path: Path) -> None:
    """UTC로 비교하면 한국 시각 기준으로 아직 오지 않은 회차를 지난 것으로 버린다."""
    entry = monitor_dict(targets=[{"date": "2026-07-28", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    # UTC 2026-07-28 01:00 == KST 10:00. 11:00 회차는 아직 남아 있다.
    (monitor,) = active_at(config, datetime(2026, 7, 28, 1, 0, tzinfo=UTC))
    assert [t.strftime("%H:%M") for t in monitor.targets[0].times] == ["11:00"]


def test_monitor_with_only_past_dates_becomes_inactive(tmp_path: Path) -> None:
    entry = monitor_dict(targets=[{"date": "2026-07-20", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    assert active_at(config, datetime(2026, 7, 28, 14, 0, tzinfo=KST)) == ()


def test_past_date_filtering_uses_korean_time(tmp_path: Path) -> None:
    """UTC 기준으로 판단하면 한국 날짜가 바뀐 직후 하루를 잘못 버린다."""
    entry = monitor_dict(targets=[{"date": "2026-07-28", "times": ["11:00"]}])
    config = load_config(write_config(tmp_path, monitors=[entry]))

    # UTC 2026-07-27 16:00 == KST 2026-07-28 01:00. 대상 날짜는 '오늘'이다.
    utc_now = datetime(2026, 7, 27, 16, 0, tzinfo=UTC)
    assert len(active_at(config, utc_now)) == 1


# --- 활성 대상: 야놀자 ------------------------------------------------------


def test_yanolja_monitor_is_active_regardless_of_time_of_day(tmp_path: Path) -> None:
    """회차 시각이 없으므로 지난 회차 걷어내기가 적용되지 않는다."""
    config = load_config(write_config(tmp_path, monitors=[yanolja_dict()]))
    now = datetime(2026, 11, 8, 23, 0, tzinfo=KST)
    (monitor,) = active_at(config, now)
    assert monitor.variants == (15375322, 15375323)


def test_expired_yanolja_monitor_is_inactive(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_dict()]))
    assert active_at(config, datetime(2026, 11, 9, 0, 0, tzinfo=KST)) == ()


def test_disabled_yanolja_monitor_is_inactive(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_dict(enabled=False)]))
    assert active_at(config, datetime(2026, 10, 19, 0, 0, tzinfo=KST)) == ()


def yanolja_without_expiry() -> dict[str, Any]:
    entry = yanolja_dict()
    del entry["expires_at"]
    return entry


#: 판매 종료일이 알려진 옵션. 나머지 옵션(15375323)은 아직 모른다.
KNOWN_END = {variant_key("vivaldi-premium", 15375322): date(2026, 11, 8)}


def test_variant_drops_at_2359_of_its_sale_end_date(tmp_path: Path) -> None:
    """판매 종료일에는 시각이 없다. 그날 23:59에 빠진다(네이버 회차·maxerve 입차 시각과 같게)."""
    config = load_config(write_config(tmp_path, monitors=[yanolja_without_expiry()]))

    (monitor,) = active_monitors(
        config, datetime(2026, 11, 8, 23, 58, tzinfo=KST), sale_ends=KNOWN_END
    )
    assert monitor.variants == (15375322, 15375323)

    (monitor,) = active_monitors(
        config, datetime(2026, 11, 8, 23, 59, tzinfo=KST), sale_ends=KNOWN_END
    )
    assert monitor.variants == (15375323,)


def test_variant_with_unknown_sale_end_stays_until_the_first_check(tmp_path: Path) -> None:
    """첫 조회 전에는 끝을 모른다. 조회해야 끝을 알 수 있으므로 남긴다."""
    config = load_config(write_config(tmp_path, monitors=[yanolja_without_expiry()]))
    (monitor,) = active_at(config, datetime(2099, 1, 1, tzinfo=KST))
    assert monitor.variants == (15375322, 15375323)


def test_yanolja_monitor_is_inactive_once_every_variant_ended(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_without_expiry()]))
    ends = {
        variant_key("vivaldi-premium", 15375322): date(2026, 11, 8),
        variant_key("vivaldi-premium", 15375323): date(2026, 11, 1),
    }
    assert active_monitors(config, datetime(2026, 11, 9, 0, 0, tzinfo=KST), sale_ends=ends) == ()


def test_sale_end_of_another_monitor_does_not_apply(tmp_path: Path) -> None:
    """상태 키에 모니터 id가 들어간다. 같은 옵션이라도 다른 모니터의 기록은 쓰지 않는다."""
    entry = {**yanolja_without_expiry(), "id": "other"}
    config = load_config(write_config(tmp_path, monitors=[entry]))
    (monitor,) = active_monitors(
        config, datetime(2026, 11, 9, 0, 0, tzinfo=KST), sale_ends=KNOWN_END
    )
    assert monitor.variants == (15375322, 15375323)


def test_earlier_expires_at_still_cuts_a_yanolja_monitor(tmp_path: Path) -> None:
    config = load_config(
        write_config(tmp_path, monitors=[yanolja_dict(expires_at="2026-11-01T12:00:00+09:00")])
    )
    now = datetime(2026, 11, 1, 12, 1, tzinfo=KST)
    assert active_monitors(config, now, sale_ends=KNOWN_END) == ()


def recorded(end: date | None, fingerprint: str | None = "yanolja/10374449") -> SlotState:
    """조회가 남긴 야놀자 옵션 상태."""
    return SlotState(
        status="sold_out",
        remaining=0,
        last_checked_at=None,
        last_changed_at=None,
        last_notified_remaining=None,
        consecutive_errors=0,
        last_error=None,
        fingerprint=fingerprint,
        sale_end_date=end,
    )


def test_known_sale_ends_lists_only_recorded_ends(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, monitors=[yanolja_without_expiry()]))
    state = State(
        slots={
            variant_key("vivaldi-premium", 15375322): recorded(date(2026, 11, 8)),
            variant_key("vivaldi-premium", 15375323): recorded(None),
        }
    )
    assert known_sale_ends(config, state) == KNOWN_END


@pytest.mark.parametrize(
    ("fingerprint", "known"),
    [("yanolja/10374449", True), (None, True), ("yanolja/1", False)],
    ids=["same-product", "no-fingerprint", "other-product"],
)
def test_known_sale_ends_ignores_an_end_recorded_for_another_product(
    tmp_path: Path, fingerprint: str | None, known: bool
) -> None:
    """같은 id로 URL만 바꾸면 키가 같아도 지난 상품의 끝이다. 지문이 없는 기록은 일치로 본다."""
    config = load_config(write_config(tmp_path, monitors=[yanolja_without_expiry()]))
    key = variant_key("vivaldi-premium", 15375322)
    state = State(slots={key: recorded(date(2026, 11, 8), fingerprint)})
    assert (key in known_sale_ends(config, state)) is known


# --- 요청 그룹화 ----------------------------------------------------------


def test_groups_variants_of_the_same_product_across_monitors(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            yanolja_dict(id="a", variants=[15375322]),
            yanolja_dict(id="b", variants=[15375323, 15375324]),
        ],
    )
    (request,) = group_requests(load_config(path).monitors)
    assert isinstance(request, VariantRequest)
    assert request.product == YanoljaProduct(product_id=10374449)
    assert [(m.id, v) for m, v in request.slots] == [
        ("a", 15375322),
        ("b", 15375323),
        ("b", 15375324),
    ]


def test_different_yanolja_products_are_not_grouped(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            yanolja_dict(id="a"),
            yanolja_dict(id="b", url="https://leisure-web.yanolja.com/leisure/1"),
        ],
    )
    assert len(group_requests(load_config(path).monitors)) == 2


def test_mixed_providers_produce_one_request_per_product(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(), yanolja_dict()])
    requests = group_requests(load_config(path).monitors)
    assert [type(r) for r in requests] == [ScheduleRequest, VariantRequest]
    assert [len(r.slots) for r in requests] == [2, 2]


def test_grouping_ignores_disabled_yanolja_monitor_without_variants(tmp_path: Path) -> None:
    entry = yanolja_dict(enabled=False)
    del entry["variants"]
    assert group_requests(load_config(write_config(tmp_path, monitors=[entry])).monitors) == ()


def test_groups_same_product_and_date_into_one_request(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))
    (request,) = group_requests(config.monitors)
    assert isinstance(request, ScheduleRequest)
    assert request.identifiers.biz_item_id == "7804183"
    assert request.date == date(2026, 8, 29)
    assert [t for _, t in request.slots] == [time(11, 0), time(14, 0)]


def test_groups_one_request_per_date(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(
                targets=[
                    {"date": "2026-08-29", "times": ["11:00"]},
                    {"date": "2026-08-30", "times": ["14:00", "17:00"]},
                ]
            )
        ],
    )
    requests = group_requests(load_config(path).monitors)
    assert [(r.date, len(r.slots)) for r in requests if isinstance(r, ScheduleRequest)] == [
        (date(2026, 8, 29), 1),
        (date(2026, 8, 30), 2),
    ]


def test_groups_across_monitors_sharing_product_and_date(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(id="a", targets=[{"date": "2026-08-29", "times": ["11:00"]}]),
            monitor_dict(id="b", targets=[{"date": "2026-08-29", "times": ["14:00"]}]),
        ],
    )
    (request,) = group_requests(load_config(path).monitors)
    assert isinstance(request, ScheduleRequest)
    assert [(m.id, t) for m, t in request.slots] == [("a", time(11, 0)), ("b", time(14, 0))]


def test_different_products_are_not_grouped(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        monitors=[
            monitor_dict(id="a", targets=[{"date": "2026-08-29", "times": ["11:00"]}]),
            monitor_dict(
                id="b",
                url="https://m.booking.naver.com/booking/6/bizes/333/items/444",
                targets=[{"date": "2026-08-29", "times": ["11:00"]}],
            ),
        ],
    )
    requests = group_requests(load_config(path).monitors)
    assert len(requests) == 2


def test_grouping_ignores_monitors_without_targets(tmp_path: Path) -> None:
    path = write_config(tmp_path, monitors=[monitor_dict(enabled=False, targets=[])])
    assert group_requests(load_config(path).monitors) == ()


# --- 저장소에 커밋된 설정 파일 --------------------------------------------


@pytest.mark.parametrize("filename", ["monitors.json", "monitors.example.json"])
def test_committed_config_files_are_valid(filename: str) -> None:
    config = load_config(REPO_ROOT / filename)
    assert config.monitors
