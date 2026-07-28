"""Run failover tests via Fabric."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from bond_wait import wait_for_link_ready
from config import PING_COUNT, PING_RETRY_WAIT_SEC, PING_TIMEOUT_SEC, SSH_USER, STATES
from models import HaMode, ServerProfile, TestResult

if TYPE_CHECKING:
    from fabric.connection import Connection


def expected_fail(state_a: str, state_b: str) -> bool:
    return state_a == "DD" or state_b == "DD"


def set_link_states(conn: Connection, profile: ServerProfile, up0: bool, up1: bool) -> None:
    for link, up in ((profile.link0, up0), (profile.link1, up1)):
        state = "up" if up else "down"
        conn.run(f"ip link set dev {link.iface} {state}", hide=True)


def restore_links(conn: Connection, profile: ServerProfile) -> None:
    set_link_states(conn, profile, True, True)


def test_connectivity(
    src_conn: Connection,
    src: ServerProfile,
    dst: ServerProfile,
    state_a: str,
    state_b: str,
) -> tuple[bool, str, float | None]:
    if expected_fail(state_a, state_b):
        return False, "expected unreachable", None

    if src.mode is HaMode.BOND and dst.mode is HaMode.BOND:
        return _ping(src_conn, dst.bond_ip or "", None)

    return _ping_any_sbr_path(src_conn, src, dst, state_a, state_b)


def _ping(
    conn: Connection,
    dest_ip: str,
    source_ip: str | None,
) -> tuple[bool, str, float | None]:
    if source_ip:
        cmd = (
            f"ping -c {PING_COUNT} -W {PING_TIMEOUT_SEC} "
            f"-I {source_ip} {dest_ip}"
        )
        label = f"{source_ip} -> {dest_ip}"
    else:
        cmd = f"ping -c {PING_COUNT} -W {PING_TIMEOUT_SEC} {dest_ip}"
        label = dest_ip

    result = conn.run(cmd, warn=True, hide=True)
    latency = _parse_ping_rtt(result.stdout)
    if result.ok:
        return True, label, latency

    if PING_RETRY_WAIT_SEC > 0:
        time.sleep(PING_RETRY_WAIT_SEC)
        result = conn.run(cmd, warn=True, hide=True)
        latency = _parse_ping_rtt(result.stdout)
        if result.ok:
            return True, label, latency

    return False, label, latency


def _ping_any_sbr_path(
    src_conn: Connection,
    src: ServerProfile,
    dst: ServerProfile,
    state_a: str,
    state_b: str,
) -> tuple[bool, str, float | None]:
    up0_a, up1_a = STATES[state_a]
    up0_b, up1_b = STATES[state_b]

    src_links = [
        (src.link0, up0_a),
        (src.link1, up1_a),
    ]
    dst_links = [
        (dst.link0, up0_b),
        (dst.link1, up1_b),
    ]

    attempts: list[str] = []
    best_latency: float | None = None

    for src_link, src_up in src_links:
        if not src_up:
            continue
        for dst_link, dst_up in dst_links:
            if not dst_up:
                continue

            src_ip, dst_ip = _endpoint_ips(src, dst, src_link, dst_link)
            ok, label, latency = _ping(src_conn, dst_ip, src_ip)
            attempts.append(f"{label}:{'ok' if ok else 'fail'}")
            if ok:
                if latency is not None and (best_latency is None or latency < best_latency):
                    best_latency = latency
                return True, label, best_latency

    return False, "; ".join(attempts) or "no up link pairs", best_latency


def _endpoint_ips(
    src: ServerProfile,
    dst: ServerProfile,
    src_link,
    dst_link,
) -> tuple[str, str]:
    if src.mode is HaMode.BOND:
        src_ip = None
    else:
        src_ip = src_link.ip

    if dst.mode is HaMode.BOND:
        dst_ip = dst.bond_ip or ""
    else:
        dst_ip = dst_link.ip

    return src_ip or "", dst_ip


def _parse_ping_rtt(output: str) -> float | None:
    match = re.search(r"rtt min/avg/max/mdev = [\d.]+/([\d.]+)/", output)
    if match:
        return float(match.group(1))
    return None


def run_one_test(
    src_conn: Connection,
    dst_conn: Connection,
    src: ServerProfile,
    dst: ServerProfile,
    state_a: str,
    state_b: str,
    batch: int,
) -> TestResult:
    up_a = STATES[state_a]
    up_b = STATES[state_b]

    try:
        set_link_states(src_conn, src, *up_a)
        set_link_states(dst_conn, dst, *up_b)
        wait_for_link_ready(src_conn, src, *up_a)
        wait_for_link_ready(dst_conn, dst, *up_b)

        ok, detail, latency = test_connectivity(
            src_conn, src, dst, state_a, state_b
        )

        if expected_fail(state_a, state_b):
            status = "EXPECTED"
        elif ok:
            status = "PASS"
        else:
            status = "FAIL"

        return TestResult(
            batch=batch,
            source=src.name,
            dest=dst.name,
            state_a=state_a,
            state_b=state_b,
            status=status,
            detail=detail,
            latency_ms=latency,
        )
    finally:
        restore_links(src_conn, src)
        restore_links(dst_conn, dst)
        wait_for_link_ready(src_conn, src, True, True)
        wait_for_link_ready(dst_conn, dst, True, True)


def test_pair(
    src: ServerProfile,
    dst: ServerProfile,
    batch: int,
    state_order: tuple[str, ...],
) -> list[TestResult]:
    from fabric import Connection

    results: list[TestResult] = []
    with Connection(src.name, user=SSH_USER) as src_conn, Connection(
        dst.name, user=SSH_USER
    ) as dst_conn:
        for state_a in state_order:
            for state_b in state_order:
                results.append(
                    run_one_test(
                        src_conn, dst_conn, src, dst, state_a, state_b, batch
                    )
                )
    return results
