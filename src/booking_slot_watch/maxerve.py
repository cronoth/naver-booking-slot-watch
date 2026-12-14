"""maxerve(인천공항 T1 공식 주차대행) 예약 페이지 클라이언트.

빈자리 API가 따로 없다. 예약 페이지가 쓰는 두 가지를 그대로 읽는다.

- `usedate_check.aspx`에 입차일과 유형을 POST하면 그날 예약 건수를 숫자 하나로 돌려준다.
- 정원은 페이지 JS에 박혀 있다(`var cnt = 700;`과 기간별 `cnt = 300;`).

잔여 = 정원 − 예약 건수. 정원은 조회할 때마다 페이지에서 읽어, 사이트가 정원을
늘려도 따라간다.

사이트 JS는 건수 응답이 숫자가 아니면 `parseInt(...) || 0`으로 0건, 즉 빈자리로
읽는다. 여기서는 `malformed_response`다. 오류 페이지가 "700석 잔여" 알림이 되면 안 된다.

공식 공개 API가 아니므로 형식이 바뀌면 `MaxerveApiError`로 끝난다. 조회 실패를
매진으로 바꾸지 않는 것은 다른 제공자 모듈과 같은 계약이다.
"""

import re
from dataclasses import dataclass
from datetime import date

from .http_client import FetchError, RetryingClient

RESERVE_URL = "https://maxerve-mparking.com/reserve/"
COUNT_URL = RESERVE_URL + "usedate_check.aspx"
#: 일반 주차대행. 프리미엄(`P`)은 감시하지 않는다.
NORMAL_VALET_TYPE = "D"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9",
}

_DEFAULT_CNT = re.compile(r"\bvar\s+cnt\s*=\s*([0-9]+)\s*;")
_OVERRIDE_CNT = re.compile(
    r'if\s*\(\s*post_use_date\s*>=\s*"([0-9]{4}-[0-9]{2}-[0-9]{2})"\s*&&\s*'
    r'post_use_date\s*<=\s*"([0-9]{4}-[0-9]{2}-[0-9]{2})"\s*\)\s*\{\s*cnt\s*=\s*([0-9]+)\s*;'
)
#: 페이지의 모든 정원 대입(오른쪽 값과 연산자를 가리지 않는다). 비교식(`>=`, `==`)은 세지 않는다.
#: 위 두 형식으로 설명되지 않는 것이 있으면 규칙이 바뀐 것이다.
_ANY_CNT = re.compile(r"\bcnt\s*(?:[-+*/%]?=(?!=)|\+\+|--)|(?:\+\+|--)\s*cnt\b")
_COUNT_BODY = re.compile(r"[0-9]+")


class MaxerveApiError(FetchError):
    """maxerve 조회 실패. `kind`로 실패 종류를 구분해 로그와 백오프에 쓴다."""


@dataclass(frozen=True)
class CapacityOverride:
    """`start`~`end`(양 끝 포함) 입차일에 적용하는 정원."""

    start: date
    end: date
    capacity: int


@dataclass(frozen=True)
class CapacityRule:
    default: int
    overrides: tuple[CapacityOverride, ...]

    def capacity_for(self, target: date) -> int:
        for override in self.overrides:
            if override.start <= target <= override.end:
                return override.capacity
        return self.default


def _malformed(message: str) -> MaxerveApiError:
    """응답 형식이 예상과 다를 때 쓰는 오류. 정원이나 건수를 지어내지 않도록 항상 예외다."""
    return MaxerveApiError(message, kind="malformed_response")


def parse_capacity_rule(html: str) -> CapacityRule:
    """예약 페이지 HTML에서 일반 주차대행 정원 규칙을 읽는다. 순수 함수."""
    defaults = _DEFAULT_CNT.findall(html)
    if len(defaults) != 1:
        raise _malformed(f"기본 정원(var cnt = N;)이 정확히 1개가 아니다: {len(defaults)}개")

    overrides: list[CapacityOverride] = []
    for start, end, capacity in _OVERRIDE_CNT.findall(html):
        try:
            overrides.append(
                CapacityOverride(date.fromisoformat(start), date.fromisoformat(end), int(capacity))
            )
        except ValueError as exc:
            raise _malformed(f"정원 기간이 실제 날짜가 아니다: {start}~{end}") from exc

    # 기간이 겹치면 `if`를 연달아 쓴 것(마지막이 이긴다)인지 `else if`(처음이 이긴다)인지
    # 정규식으로 가릴 수 없다. 추측하지 않는다.
    ordered = sorted(overrides, key=lambda override: override.start)
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if current.start <= previous.end:
            raise _malformed(
                "정원 기간이 겹친다: "
                f"{previous.start}~{previous.end}, {current.start}~{current.end}"
            )

    assignments = len(_ANY_CNT.findall(html))
    if assignments != 1 + len(overrides):
        raise _malformed(
            f"이해하지 못한 정원 대입이 있다: 대입 {assignments}개, 해석 {1 + len(overrides)}개"
        )
    return CapacityRule(default=int(defaults[0]), overrides=tuple(overrides))


def parse_booked_count(text: str) -> int:
    """`usedate_check.aspx` 응답 본문을 예약 건수로 바꾼다. 순수 함수."""
    body = text.strip()
    if _COUNT_BODY.fullmatch(body) is None:
        raise _malformed(f"예약 건수가 정수가 아니다: {body[:100]!r}")
    return int(body)


class MaxerveClient(RetryingClient):
    """예약 페이지와 예약 건수 조회 전용 클라이언트."""

    error_class = MaxerveApiError
    session_label = "Maxerve"

    def fetch_capacity_rule(self) -> CapacityRule:
        return self._run_with_retry(self._attempt_capacity_rule)

    def fetch_booked_count(self, target: date) -> int:
        return self._run_with_retry(lambda: self._attempt_booked_count(target))

    def _attempt_capacity_rule(self) -> CapacityRule:
        response = self._send("get", RESERVE_URL, headers=DEFAULT_HEADERS)
        return parse_capacity_rule(response.text)

    def _attempt_booked_count(self, target: date) -> int:
        response = self._send(
            "post",
            COUNT_URL,
            headers=DEFAULT_HEADERS,
            data={"u_date": target.isoformat(), "v_type": NORMAL_VALET_TYPE},
        )
        return parse_booked_count(response.text)
