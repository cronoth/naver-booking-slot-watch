"""monitors.json 읽기·검증과 활성 대상 계산.

검증 규칙은 docs/CONFIG_AND_STATE.md 3절을 따른다.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .models import (
    BookingIdentifiers,
    Config,
    FetchRequest,
    MaxerveValet,
    MonitorConfig,
    ScheduleRequest,
    SlotRequest,
    SlotTarget,
    ValetRequest,
    ValetSlotRequest,
    VariantRequest,
    VariantSlotRequest,
    YanoljaProduct,
)
from .state import State, variant_key

CONFIG_VERSION = 1
DEFAULT_THRESHOLD = 1
DEFAULT_ERROR_ALERT_THRESHOLD = 3

_BOOKING_PATH = re.compile(r"^/booking/(\d+)/bizes/(\d+)/items/(\d+)/?$")
_YANOLJA_LEISURE_PATH = re.compile(r"^/leisure/(\d+)/?$")
_MAXERVE_HOSTS = frozenset({"maxerve-mparking.com", "www.maxerve-mparking.com"})
_MAXERVE_RESERVE_PATH = re.compile(r"^/reserve/?$")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_PATTERN = re.compile(r"^\d{2}:\d{2}$")

KST = ZoneInfo("Asia/Seoul")

#: 시각이 원래 없는 끝(날짜만 쓴 expires_at, 야놀자 판매 종료일)은 그날 이 시각이다.
#: 예약 대상이 되는 시각(네이버 회차, maxerve 입차 시각)은 기본값 없이 필수다.
END_OF_DAY = time(23, 59)

# 오타를 조용히 무시하면 안 된다. `expires_at`을 `expire_at`으로 잘못 쓰면
# 만료가 사라져 감시가 영구히 이어진다.
_ROOT_KEYS = frozenset({"version", "defaults", "monitors"})
_DEFAULTS_KEYS = frozenset(
    {
        "notify_when_remaining_at_least",
        "notify_on_initial_available",
        "notify_on_increase",
        "error_alert_threshold",
    }
)
_MONITOR_KEYS = frozenset(
    {
        "id",
        "name",
        "enabled",
        "url",
        "targets",
        "variants",
        "expires_at",
        "notify_when_remaining_at_least",
        "notify_on_initial_available",
        "notify_on_increase",
    }
)
_TARGET_KEYS = frozenset({"date", "times"})


class ConfigError(Exception):
    """설정이 유효하지 않다. 이 예외는 실행을 시작하기 전에 종료시킨다."""


def parse_monitor_url(url: str) -> BookingIdentifiers | YanoljaProduct | MaxerveValet:
    """URL 호스트로 제공자를 가르고 상품 식별자를 추출한다. provider 필드는 따로 두지 않는다."""
    _reject_non_ascii(url)
    host = urlparse(url).hostname or ""
    if host == "yanolja.com" or host.endswith(".yanolja.com"):
        match = _YANOLJA_LEISURE_PATH.match(urlparse(url).path)
        if match is None:
            raise ConfigError(f"/leisure/{{productId}} 경로가 아니다: {url!r}")
        return YanoljaProduct(product_id=int(match.group(1)))
    if host in _MAXERVE_HOSTS:
        if _MAXERVE_RESERVE_PATH.match(urlparse(url).path) is None:
            raise ConfigError(f"maxerve 예약 페이지(/reserve/) 경로가 아니다: {url!r}")
        return MaxerveValet()
    if host == "booking.naver.com" or host.endswith(".booking.naver.com"):
        return parse_booking_url(url)
    raise ConfigError(f"네이버 예약·야놀자 레저·maxerve 예약 URL이 아니다: {url!r}")


def _reject_non_ascii(url: str) -> None:
    if not url.isascii():
        # 이 URL은 ntfy Click 헤더로 나간다. HTTP 헤더는 latin-1로 인코딩되므로
        # non-ASCII가 섞이면 알림 전송이 UnicodeEncodeError로 죽는다.
        raise ConfigError(f"URL에 ASCII가 아닌 문자가 있다(퍼센트 인코딩 필요): {url!r}")


def parse_booking_url(url: str) -> BookingIdentifiers:
    """네이버 예약 URL에서 businessTypeId·businessId·bizItemId를 추출한다."""
    _reject_non_ascii(url)
    host = urlparse(url).hostname or ""
    if host != "booking.naver.com" and not host.endswith(".booking.naver.com"):
        raise ConfigError(f"네이버 예약 URL이 아니다: {url!r}")
    match = _BOOKING_PATH.match(urlparse(url).path)
    if match is None:
        raise ConfigError(f"/booking/{{type}}/bizes/{{biz}}/items/{{item}} 경로가 아니다: {url!r}")
    business_type_id, business_id, biz_item_id = match.groups()
    return BookingIdentifiers(
        business_type_id=int(business_type_id),
        business_id=business_id,
        biz_item_id=biz_item_id,
    )


def load_config(path: Path) -> Config:
    """설정 파일을 읽고 검증한다. 오류가 하나라도 있으면 ConfigError를 던진다."""
    raw = _read_json(path)
    if not isinstance(raw, dict):
        raise ConfigError(f"설정 최상위는 객체여야 한다: {path}")
    _reject_unknown_keys(raw, _ROOT_KEYS, "설정 최상위")
    if raw.get("version") != CONFIG_VERSION:
        raise ConfigError(f"지원하지 않는 version: {raw.get('version')!r} (필요: {CONFIG_VERSION})")

    defaults = raw.get("defaults", {})
    if not isinstance(defaults, dict):
        raise ConfigError("defaults는 객체여야 한다")
    _reject_unknown_keys(defaults, _DEFAULTS_KEYS, "defaults")

    entries = raw.get("monitors")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("monitors는 비어 있지 않은 배열이어야 한다")

    monitors = tuple(_parse_monitor(entry, defaults) for entry in entries)
    seen: set[str] = set()
    for monitor in monitors:
        if monitor.id in seen:
            raise ConfigError(f"monitor id 중복: {monitor.id}")
        seen.add(monitor.id)

    return Config(
        monitors=monitors,
        error_alert_threshold=_merged_int(
            {}, defaults, "error_alert_threshold", DEFAULT_ERROR_ALERT_THRESHOLD, minimum=1
        ),
    )


def active_monitors(
    config: Config, now: datetime, *, sale_ends: Mapping[str, date]
) -> tuple[MonitorConfig, ...]:
    """지금 조회할 가치가 있는 모니터만, 끝난 대상을 걷어낸 상태로 돌려준다.

    `sale_ends`는 조회로 알아낸 야놀자 옵션별 판매 종료일이다(상태 키 → 날짜,
    `known_sale_ends`). 생략하면 야놀자 감시가 끝나지 않으므로 필수다.
    """
    now_kst = now.astimezone(KST)
    active: list[MonitorConfig] = []
    for monitor in config.monitors:
        if not monitor.enabled:
            continue
        if monitor.expires_at is not None and now >= monitor.expires_at:
            continue
        if isinstance(monitor.identifiers, YanoljaProduct):
            # 판매 종료일에는 시각이 없어 그날 23:59에 빠진다. 첫 조회 전에는 아직
            # 모르므로 남긴다. 조회해야 종료일을 알 수 있다.
            variants = tuple(
                variant_id
                for variant_id in monitor.variants
                if (end := sale_ends.get(variant_key(monitor.id, variant_id))) is None
                or not sale_ended(end, now)
            )
            if variants:
                active.append(replace(monitor, variants=variants))
            continue
        # 네이버 회차 시각과 maxerve 입차 시각은 같게 다룬다. 그 시각이 되면 빠진다.
        targets = tuple(
            remaining
            for target in monitor.targets
            if (remaining := _remaining_target(target, now_kst)) is not None
        )
        if not targets:
            continue
        active.append(replace(monitor, targets=targets))
    return tuple(active)


def fingerprint(identifiers: BookingIdentifiers | YanoljaProduct | MaxerveValet) -> str:
    """상태가 어느 상품에서 나왔는지 알아보는 지문."""
    if isinstance(identifiers, YanoljaProduct):
        return f"yanolja/{identifiers.product_id}"
    if isinstance(identifiers, MaxerveValet):
        return "maxerve/reserve"
    return (
        f"{identifiers.business_type_id}/{identifiers.business_id}/{identifiers.biz_item_id}"
    )


def known_sale_ends(config: Config, state: State) -> dict[str, date]:
    """상태 파일에 남은 야놀자 옵션별 판매 종료일. 상태 키 → 날짜. 모르는 옵션은 빠진다.

    다른 상품에서 나온 기록은 쓰지 않는다. 같은 id로 URL만 바꾸면 상태 키가 같아도 지난
    상품의 끝이다. 그 끝으로 거르면 조회를 하지 않아 상태 초기화에도 닿지 못하고 감시가
    조용히 꺼진다. 지문이 없는(지문을 남기기 전) 기록은 조회 때처럼 일치로 본다.
    """
    ends: dict[str, date] = {}
    for monitor in config.monitors:
        if not isinstance(monitor.identifiers, YanoljaProduct):
            continue
        product = fingerprint(monitor.identifiers)
        for variant_id in monitor.variants:
            key = variant_key(monitor.id, variant_id)
            slot = state.slots.get(key)
            if slot is None or slot.sale_end_date is None:
                continue
            if slot.fingerprint in (None, product):
                ends[key] = slot.sale_end_date
    return ends


def sale_ended(end: date, now: datetime) -> bool:
    """야놀자 판매 종료일은 시각이 없어 그날 23:59(KST)에 끝난다."""
    return datetime.combine(end, END_OF_DAY, tzinfo=KST) <= now


def _remaining_target(target: SlotTarget, now: datetime) -> SlotTarget | None:
    """지난 회차를 걷어낸 대상. 남은 시각이 없으면 None.

    지난 날짜는 예약할 수 없고, 계속 조회하면 빈 응답으로 오류만 쌓인다. 오늘도
    이미 시작된 회차는 같다 — 판매 시스템이 지난 회차 재고를 이상하게 돌려주면
    참여할 수 없는 회차에 예약 가능 알림이 나간다. 유예 시간은 두지 않는다.
    """
    if target.date < now.date():
        return None
    if target.date > now.date():
        return target
    times = tuple(
        target_time
        for target_time in target.times
        if datetime.combine(target.date, target_time, tzinfo=KST) > now
    )
    return SlotTarget(date=target.date, times=times) if times else None


def group_requests(monitors: Iterable[MonitorConfig]) -> tuple[FetchRequest, ...]:
    """조회 한 번 단위로 묶는다.

    네이버는 상품 + 날짜가 같은 회차를 GraphQL 호출 하나로, 야놀자는 같은 상품의
    옵션들을 페이지 조회 하나로, maxerve는 모든 입차일을 한 묶음으로 처리한다.
    네이버 → 야놀자 → maxerve 순서다.
    """
    schedules: dict[tuple[BookingIdentifiers, date], list[SlotRequest]] = {}
    products: dict[YanoljaProduct, list[VariantSlotRequest]] = {}
    valet_slots: list[ValetSlotRequest] = []
    for monitor in monitors:
        identifiers = monitor.identifiers
        if isinstance(identifiers, YanoljaProduct):
            if monitor.variants:
                slots = products.setdefault(identifiers, [])
                slots.extend((monitor, variant_id) for variant_id in monitor.variants)
            continue
        if isinstance(identifiers, MaxerveValet):
            valet_slots.extend((monitor, target.date) for target in monitor.targets)
            continue
        for target in monitor.targets:
            schedule_slots = schedules.setdefault((identifiers, target.date), [])
            schedule_slots.extend((monitor, target_time) for target_time in target.times)
    schedule_requests: tuple[FetchRequest, ...] = tuple(
        ScheduleRequest(identifiers=identifiers, date=target_date, slots=tuple(slots))
        for (identifiers, target_date), slots in schedules.items()
    )
    variant_requests: tuple[FetchRequest, ...] = tuple(
        VariantRequest(product=product, slots=tuple(slots)) for product, slots in products.items()
    )
    valet_requests: tuple[FetchRequest, ...] = (
        (ValetRequest(slots=tuple(valet_slots)),) if valet_slots else ()
    )
    return schedule_requests + variant_requests + valet_requests


def target_count(monitor: MonitorConfig) -> int:
    """감시 대상 수. 네이버는 시간 회차 수, 야놀자는 옵션 수, maxerve는 입차일 수다."""
    return sum(len(target.times) for target in monitor.targets) + len(monitor.variants)


def _reject_unknown_keys(raw: dict[str, Any], known: frozenset[str], where: str) -> None:
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"{where}에 알 수 없는 키가 있다: {', '.join(unknown)}")


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"설정 파일을 읽을 수 없다: {path} ({exc.strerror})") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"설정 JSON 파싱 실패: {path} ({exc})") from exc


def _parse_monitor(entry: Any, defaults: dict[str, Any]) -> MonitorConfig:
    if not isinstance(entry, dict):
        raise ConfigError(f"monitors 항목은 객체여야 한다: {entry!r}")
    raw_id = entry.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ConfigError(f"monitor id가 비어 있다: {raw_id!r}")
    monitor_id = raw_id.strip()
    try:
        return _build_monitor(monitor_id, entry, defaults)
    except ConfigError as exc:
        raise ConfigError(f"monitor {monitor_id}: {exc}") from exc


def _build_monitor(
    monitor_id: str, entry: dict[str, Any], defaults: dict[str, Any]
) -> MonitorConfig:
    _reject_unknown_keys(entry, _MONITOR_KEYS, "monitor")
    enabled = entry.get("enabled")
    if not isinstance(enabled, bool):
        raise ConfigError(f"enabled는 true 또는 false여야 한다: {enabled!r}")
    url = _required_str(entry, "url")
    identifiers = parse_monitor_url(url)
    threshold = _merged_int(
        entry, defaults, "notify_when_remaining_at_least", DEFAULT_THRESHOLD, minimum=1
    )

    expires_at = _parse_expires_at(entry.get("expires_at"))
    targets: tuple[SlotTarget, ...] = ()
    variants: tuple[int, ...] = ()
    if isinstance(identifiers, MaxerveValet):
        if "variants" in entry:
            raise ConfigError("maxerve 모니터에는 variants를 쓸 수 없다(targets를 쓴다)")
        targets = _parse_targets(entry.get("targets"), valet=True)
        if enabled and not targets:
            raise ConfigError("활성 maxerve 모니터에는 최소 하나의 입차일(targets)이 필요하다")
    elif isinstance(identifiers, YanoljaProduct):
        if "targets" in entry:
            raise ConfigError("야놀자 모니터에는 targets를 쓸 수 없다(variants를 쓴다)")
        variants = _parse_variants(entry.get("variants"))
        if enabled and not variants:
            raise ConfigError("활성 야놀자 모니터에는 최소 하나의 variant가 필요하다")
        if threshold != 1:
            # 판매 상태만 보므로 remaining은 0 또는 1이다. 2 이상이면 알림이 영원히 안 간다.
            raise ConfigError(
                f"야놀자 모니터는 notify_when_remaining_at_least를 1로만 둘 수 있다: {threshold}"
            )
    else:
        if "variants" in entry:
            raise ConfigError("네이버 모니터에는 variants를 쓸 수 없다(targets를 쓴다)")
        targets = _parse_targets(entry.get("targets"))
        if enabled and not targets:
            raise ConfigError("활성 모니터에는 최소 하나의 대상 회차가 필요하다")

    return MonitorConfig(
        id=monitor_id,
        name=_required_str(entry, "name"),
        enabled=enabled,
        url=url,
        identifiers=identifiers,
        targets=targets,
        threshold=threshold,
        notify_on_initial_available=_merged_bool(
            entry, defaults, "notify_on_initial_available", True
        ),
        notify_on_increase=_merged_bool(entry, defaults, "notify_on_increase", True),
        expires_at=expires_at,
        variants=variants,
    )


def _parse_variants(raw: Any) -> tuple[int, ...]:
    """야놀자 옵션(variant) ID 목록. 비활성 모니터는 생략할 수 있다."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"variants는 배열이어야 한다: {raw!r}")
    variants: list[int] = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ConfigError(f"variants 항목은 양의 정수(variantId)여야 한다: {value!r}")
        if value in variants:
            raise ConfigError(f"variant 중복: {value}")
        variants.append(value)
    return tuple(variants)


def _parse_targets(raw: Any, *, valet: bool = False) -> tuple[SlotTarget, ...]:
    """대상 날짜와 시각. 네이버·maxerve가 같은 모양(`date`·`times`)을 쓴다.

    시각은 예약할 대상(네이버 회차, maxerve 입차 시각)이라 생략할 수 없다.
    maxerve 입차 시각은 하나다.
    """
    if not isinstance(raw, list):
        raise ConfigError(f"targets는 배열이어야 한다: {raw!r}")
    targets: list[SlotTarget] = []
    seen_dates: set[date] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ConfigError(f"targets 항목은 객체여야 한다: {item!r}")
        _reject_unknown_keys(item, _TARGET_KEYS, "targets 항목")
        target_date = _parse_date(item.get("date"))
        if target_date in seen_dates:
            raise ConfigError(f"date 중복: {target_date.isoformat()}")
        seen_dates.add(target_date)
        times = _parse_times(item.get("times"), target_date)
        if valet and len(times) != 1:
            raise ConfigError(
                f"{target_date.isoformat()}: maxerve 입차 시각은 하나만 쓴다: {item['times']!r}"
            )
        targets.append(SlotTarget(date=target_date, times=times))
    return tuple(targets)


def _parse_times(raw: Any, target_date: date) -> tuple[time, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{target_date.isoformat()}: times는 비어 있지 않은 배열이어야 한다")
    times: list[time] = []
    for value in raw:
        parsed = _parse_time(value, target_date)
        if parsed in times:
            raise ConfigError(f"{target_date.isoformat()}: time 중복 {value!r}")
        times.append(parsed)
    return tuple(times)


def _parse_date(value: Any) -> date:
    if not isinstance(value, str) or not _DATE_PATTERN.match(value):
        raise ConfigError(f"date는 YYYY-MM-DD 형식이어야 한다: {value!r}")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ConfigError(f"date가 실제 날짜가 아니다: {value!r}") from exc


def _parse_time(value: Any, target_date: date) -> time:
    if not isinstance(value, str) or not _TIME_PATTERN.match(value):
        raise ConfigError(f"{target_date.isoformat()}: time은 HH:MM 형식이어야 한다: {value!r}")
    try:
        return datetime.strptime(value, "%H:%M").time()
    except ValueError as exc:
        raise ConfigError(f"{target_date.isoformat()}: 없는 시각 {value!r}") from exc


def _parse_expires_at(value: Any) -> datetime | None:
    """ISO 8601 시각(offset 필수). 날짜만 쓰면 그날 23:59 KST다."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"expires_at는 ISO 8601 문자열이어야 한다: {value!r}")
    if _DATE_PATTERN.match(value):
        try:
            end_date = _parse_date(value)
        except ConfigError as exc:
            raise ConfigError(f"expires_at: {exc}") from exc
        return datetime.combine(end_date, END_OF_DAY, tzinfo=KST)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ConfigError(f"expires_at 형식 오류: {value!r}") from exc
    if parsed.utcoffset() is None:
        raise ConfigError(f"expires_at에 timezone offset이 필요하다: {value!r}")
    return parsed


def _required_str(entry: dict[str, Any], key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key}가 비어 있다: {value!r}")
    return value.strip()


def _merged_int(
    entry: dict[str, Any], defaults: dict[str, Any], key: str, fallback: int, *, minimum: int
) -> int:
    value: object = entry.get(key, defaults.get(key, fallback))
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key}는 정수여야 한다: {value!r}")
    if value < minimum:
        raise ConfigError(f"{key}는 {minimum} 이상이어야 한다: {value}")
    return value


def _merged_bool(
    entry: dict[str, Any], defaults: dict[str, Any], key: str, fallback: bool
) -> bool:
    value = entry.get(key, defaults.get(key, fallback))
    if not isinstance(value, bool):
        raise ConfigError(f"{key}는 true 또는 false여야 한다: {value!r}")
    return value
