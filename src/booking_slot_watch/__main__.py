"""CLI 진입점.

exit code 규약은 docs/IMPLEMENTATION_PLAN.md 3절과 같다.
"""

import argparse
import logging
import os
import signal
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from types import FrameType
from zoneinfo import ZoneInfo

from .config import (
    ConfigError,
    active_monitors,
    known_sale_ends,
    load_config,
    parse_monitor_url,
    target_count,
)
from .http_client import FetchError
from .maxerve import MaxerveClient
from .models import Config, MonitorConfig, YanoljaProduct
from .monitor import Clients, check_once, loop_settings_from_env, run_loop
from .naver import NaverBookingClient
from .notifier import Notifier, NotifierConfigError, ntfy_config_from_env
from .state import StateError, load_state, save_state
from .yanolja import YanoljaClient

KST = ZoneInfo("Asia/Seoul")

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_CONFIG_ERROR = 2
EXIT_NO_ACTIVE_TARGETS = 3
EXIT_ALL_CHECKS_FAILED = 4

DEFAULT_CONFIG_PATH = Path("monitors.json")
DEFAULT_STATE_PATH = Path("state/availability.json")

COMMANDS: dict[str, str] = {
    "validate-config": "monitors.json 검증",
    "check-once": "활성 대상을 한 번 조회하고 필요하면 알림",
    "monitor": "장시간 반복 감시 루프",
    "has-active-targets": "활성 대상 존재 여부를 exit code로 반환",
    "send-test-notification": "ntfy 테스트 알림 전송",
    "send-ops-alert": "운영 경고를 ntfy로 전송 (워크플로 셸에서 사용)",
    "list-variants": "야놀자 레저 상품 URL의 옵션 ID·상태·이름 출력 (variants 설정용)",
}

logger = logging.getLogger("booking_slot_watch")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="booking-slot-watch",
        description=(
            "네이버 예약 회차 잔여석·야놀자 레저 옵션 판매 상태·인천공항 T1 발렛 잔여석 감시 "
            "및 ntfy 알림"
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    created: dict[str, argparse.ArgumentParser] = {}
    for name, help_text in COMMANDS.items():
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="설정 파일 경로")
        sub.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="상태 파일 경로")
        created[name] = sub
    created["send-ops-alert"].add_argument("--message", required=True, help="보낼 경고 문구")
    created["list-variants"].add_argument("--url", required=True, help="야놀자 레저 상품 URL")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging()
    try:
        return _dispatch(args, os.environ)
    except ConfigError as exc:
        logger.error("설정 오류: %s", exc)
        return EXIT_CONFIG_ERROR
    except NotifierConfigError as exc:
        logger.error("알림 설정 오류: %s", exc)
        return EXIT_CONFIG_ERROR
    except StateError as exc:
        logger.error("상태 파일 오류: %s", exc)
        return EXIT_RUNTIME_ERROR


def _dispatch(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    if args.command == "validate-config":
        return _validate_config(args.config, args.state)
    if args.command == "has-active-targets":
        return _has_active_targets(args.config, args.state)
    if args.command == "send-test-notification":
        return _send_test_notification(env)
    if args.command == "send-ops-alert":
        return _send_ops_alert(args.message, env)
    if args.command == "check-once":
        return _check_once(args.config, args.state, env)
    if args.command == "monitor":
        return _monitor(args.config, args.state, env)
    if args.command == "list-variants":
        return _list_variants(args.url)
    logger.error("%s: 아직 구현되지 않았습니다", args.command)
    return EXIT_RUNTIME_ERROR


def _validate_config(config_path: Path, state_path: Path) -> int:
    config = load_config(config_path)
    active = _active(config, state_path)
    logger.info(
        "설정 정상: monitors=%d active=%d slots=%d",
        len(config.monitors),
        len(active),
        _count_slots(config),
    )
    return EXIT_OK


def _has_active_targets(config_path: Path, state_path: Path) -> int:
    config = load_config(config_path)
    active = _active(config, state_path)
    slots = sum(target_count(monitor) for monitor in active)
    if not slots:
        logger.info("활성 대상 없음")
        return EXIT_NO_ACTIVE_TARGETS
    logger.info("활성 대상 있음: monitors=%d slots=%d", len(active), slots)
    return EXIT_OK


def _send_test_notification(env: Mapping[str, str]) -> int:
    notifier = Notifier(ntfy_config_from_env(env))
    try:
        if not notifier.send_test():
            logger.error("테스트 알림 전송 실패")
            return EXIT_RUNTIME_ERROR
    finally:
        notifier.close()
    logger.info("테스트 알림 전송 성공")
    return EXIT_OK


def _send_ops_alert(message: str, env: Mapping[str, str]) -> int:
    """워크플로 셸에서 사용자에게 알릴 때 쓴다.

    상태 푸시가 최종 실패하면 워크플로 경고만 남아 아무도 모른다. 그 공백을 메운다.
    """
    notifier = Notifier(ntfy_config_from_env(env))
    try:
        if not notifier.notify_ops(message):
            logger.error("운영 경고 전송 실패")
            return EXIT_RUNTIME_ERROR
    finally:
        notifier.close()
    logger.info("운영 경고 전송 성공")
    return EXIT_OK


def _check_once(config_path: Path, state_path: Path, env: Mapping[str, str]) -> int:
    config = load_config(config_path)
    notifier = Notifier(ntfy_config_from_env(env))
    state = load_state(state_path)
    now = _now()

    clients = _clients()
    try:
        outcome = check_once(config, state, clients=clients, notifier=notifier, now=now)
    finally:
        clients.close()
        notifier.close()

    save_state(state_path, state, now)

    if outcome.slots_active == 0:
        logger.info("활성 대상 없음")
        return EXIT_NO_ACTIVE_TARGETS
    logger.info(
        "조회 완료: slots=%d failed=%d notified=%d",
        outcome.slots_checked,
        outcome.slots_failed,
        outcome.notifications_sent,
    )
    if outcome.slots_failed == outcome.slots_checked:
        logger.error("모든 조회 실패")
        return EXIT_ALL_CHECKS_FAILED
    return EXIT_OK


def _monitor(config_path: Path, state_path: Path, env: Mapping[str, str]) -> int:
    config = load_config(config_path)
    settings = loop_settings_from_env(env)
    notifier = Notifier(ntfy_config_from_env(env))
    state = load_state(state_path)
    should_stop = _install_stop_handlers()

    clients = _clients()
    try:
        result = run_loop(
            config,
            state,
            clients=clients,
            notifier=notifier,
            state_path=state_path,
            settings=settings,
            should_stop=should_stop,
        )
    finally:
        clients.close()
        notifier.close()

    if result.stopped_reason == "no_active_targets":
        return EXIT_NO_ACTIVE_TARGETS
    return EXIT_OK


def _list_variants(url: str) -> int:
    """야놀자 상품의 옵션 목록을 출력한다. `variants`에 넣을 variantId를 찾는 용도다."""
    identifiers = parse_monitor_url(url)
    if not isinstance(identifiers, YanoljaProduct):
        raise ConfigError(f"야놀자 레저 상품 URL이 아니다: {url!r}")

    client = YanoljaClient()
    try:
        product = client.fetch_product(identifiers.product_id)
    except FetchError as exc:
        logger.error("옵션 조회 실패: %s (%s)", exc.kind, exc)
        return EXIT_RUNTIME_ERROR
    finally:
        client.close()

    print(f"product={product.product_id} status={product.status_code}")
    print("variantId\tstatus\tgroup / name")
    for variant_id in sorted(product.variants):
        variant = product.variants[variant_id]
        print(f"{variant_id}\t{variant.status_code}\t{variant.group_name} / {variant.name}")
    return EXIT_OK


def _clients() -> Clients:
    return Clients(naver=NaverBookingClient(), yanolja=YanoljaClient(), maxerve=MaxerveClient())


def _install_stop_handlers() -> Callable[[], bool]:
    """SIGTERM/SIGINT를 받으면 루프가 정리 후 끝낼 수 있게 표시만 남긴다."""
    stopped = False

    def handler(signum: int, frame: FrameType | None) -> None:
        nonlocal stopped
        logger.info("종료 신호 수신: %s", signal.Signals(signum).name)
        stopped = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, handler)
    return lambda: stopped


def _active(config: Config, state_path: Path) -> tuple[MonitorConfig, ...]:
    """야놀자 판매 종료일은 조회 때 상태 파일에 남는다. 네트워크 없이 그 값으로 판단한다."""
    sale_ends = known_sale_ends(config, load_state(state_path))
    return active_monitors(config, _now(), sale_ends=sale_ends)


def _count_slots(config: Config) -> int:
    return sum(target_count(monitor) for monitor in config.monitors)


def _now() -> datetime:
    return datetime.now(KST)


def _configure_logging() -> None:
    if logging.getLogger().handlers:
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )


if __name__ == "__main__":
    raise SystemExit(main())
