"""Poll bond / link state until LACP has converged for the desired link layout."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from config import (
    BOND_READY_POLL_INTERVAL_SEC,
    BOND_READY_STABLE_POLLS,
    BOND_READY_TIMEOUT_SEC,
)
from models import HaMode, ServerProfile

if TYPE_CHECKING:
    from fabric.connection import Connection


@dataclass(frozen=True)
class BondSnapshot:
    bond_mii_up: bool
    num_ports: int
    slave_mii: dict[str, bool]


def parse_bonding(text: str) -> BondSnapshot:
    bond_mii_up = False
    num_ports = 0
    slave_mii: dict[str, bool] = {}
    current_slave: str | None = None
    bond_mii_seen = False

    for line in text.splitlines():
        if line.startswith("MII Status:"):
            is_up = line.split(":", 1)[1].strip().lower() == "up"
            if not bond_mii_seen:
                bond_mii_up = is_up
                bond_mii_seen = True
            elif current_slave is not None:
                slave_mii[current_slave] = is_up
                current_slave = None
        elif "Number of ports:" in line:
            num_ports = int(line.split(":")[-1].strip())
        elif line.startswith("Slave Interface:"):
            current_slave = line.split(":", 1)[1].strip()

    return BondSnapshot(bond_mii_up, num_ports, slave_mii)


def _fetch_bond_snapshot(conn: Connection, profile: ServerProfile) -> BondSnapshot:
    bond = profile.bond_master or "bond0"
    result = conn.run(f"cat /proc/net/bonding/{bond}", hide=True, warn=True)
    if not result.ok:
        return BondSnapshot(False, 0, {})
    return parse_bonding(result.stdout)


def _fetch_admin_up(conn: Connection, ifaces: tuple[str, str]) -> tuple[bool, bool]:
    states: list[bool] = []
    for iface in ifaces:
        result = conn.run(f"ip -br link show dev {iface}", hide=True, warn=True)
        up = False
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == iface:
                up = parts[1] == "UP"
                break
        states.append(up)
    return states[0], states[1]


def _admin_matches(
    actual: tuple[bool, bool],
    expected: tuple[bool, bool],
) -> bool:
    return actual == expected


def _bond_is_ready(
    snapshot: BondSnapshot,
    admin: tuple[bool, bool],
    expected: tuple[bool, bool],
) -> bool:
    if not _admin_matches(admin, expected):
        return False

    if not expected[0] and not expected[1]:
        return not snapshot.bond_mii_up or snapshot.num_ports == 0

    return snapshot.bond_mii_up and snapshot.num_ports >= 1


def _stability_key(profile: ServerProfile, ready: bool, snapshot: BondSnapshot | None) -> tuple:
    if profile.mode is HaMode.BOND and snapshot is not None:
        return (ready, snapshot.bond_mii_up)
    return (ready,)


def wait_for_link_ready(
    conn: Connection,
    profile: ServerProfile,
    up0: bool,
    up1: bool,
    *,
    timeout_sec: float | None = None,
    poll_interval_sec: float | None = None,
    stable_polls: int | None = None,
) -> bool:
    """Return True when the host reflects *up0*/*up1* and bond/LACP has stabilized."""
    timeout_sec = BOND_READY_TIMEOUT_SEC if timeout_sec is None else timeout_sec
    poll_interval_sec = (
        BOND_READY_POLL_INTERVAL_SEC if poll_interval_sec is None else poll_interval_sec
    )
    stable_polls = BOND_READY_STABLE_POLLS if stable_polls is None else stable_polls

    expected = (up0, up1)
    ifaces = (profile.link0.iface, profile.link1.iface)
    deadline = time.monotonic() + timeout_sec
    stable_count = 0
    last_key: tuple | None = None

    while time.monotonic() < deadline:
        admin = _fetch_admin_up(conn, ifaces)
        snapshot: BondSnapshot | None = None

        if profile.mode is HaMode.BOND:
            snapshot = _fetch_bond_snapshot(conn, profile)
            ready = _bond_is_ready(snapshot, admin, expected)
        else:
            ready = _admin_matches(admin, expected)

        key = _stability_key(profile, ready, snapshot)
        if ready and key == last_key:
            stable_count += 1
            if stable_count >= stable_polls:
                return True
        elif ready:
            stable_count = 1
            last_key = key
        else:
            stable_count = 0
            last_key = None

        time.sleep(poll_interval_sec)

    print(
        f"  warning: {profile.name}: bond/link not ready after {timeout_sec:.0f}s "
        f"(wanted {ifaces[0]}={'up' if up0 else 'down'}, "
        f"{ifaces[1]}={'up' if up1 else 'down'})",
        file=sys.stderr,
    )
    return False
