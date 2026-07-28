"""Shared constants and server name list."""

from __future__ import annotations

from pathlib import Path

SERVER_NAMES = [
    "srv-26-01",
    "srv-34-01",
    "srv-34-04",
    "srv-35-06",
    "srv-35-09",
    "srv-35-10",
]

SSH_USER = "root"
BOND_READY_TIMEOUT_SEC = 30
BOND_READY_POLL_INTERVAL_SEC = 0.5
BOND_READY_STABLE_POLLS = 2
PING_COUNT = 3
PING_TIMEOUT_SEC = 2
PING_RETRY_WAIT_SEC = 3
MAX_WORKERS = 3

# UU / DU / UD / DD — which slaves/links are up (link0, link1)
STATES = {
    "UU": (True, True),
    "DU": (False, True),
    "UD": (True, False),
    "DD": (False, False),
}

STATE_ORDER = ("UU", "DU", "UD", "DD")

# Interfaces ignored during SBR discovery
IGNORE_IFACE_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "bond")


def load_servers_list(path: Path) -> list[str]:
    if not path.is_file():
        raise FileNotFoundError(f"servers list not found: {path}")

    names: list[str] = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        names.append(line.split("#", 1)[0].strip())

    if not names:
        raise ValueError(f"servers list is empty: {path}")

    return names
