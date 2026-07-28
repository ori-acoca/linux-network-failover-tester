"""Auto-discover bond vs SBR HA topology on a server."""

from __future__ import annotations

import ipaddress
import json
import re
from typing import TYPE_CHECKING

from config import IGNORE_IFACE_PREFIXES
from models import HaMode, Link, ServerProfile

if TYPE_CHECKING:
    from fabric.connection import Connection


def discover_server(conn: Connection, name: str) -> ServerProfile:
    bond = _discover_bond(conn, name)
    if bond is not None:
        return bond
    return _discover_sbr(conn, name)


def _discover_bond(conn: Connection, name: str) -> ServerProfile | None:
    result = conn.run("ls /proc/net/bonding 2>/dev/null", warn=True, hide=True)
    if not result.ok or not result.stdout.strip():
        return None

    bond_names = result.stdout.split()
    bond_master = bond_names[0]
    content = conn.run(f"cat /proc/net/bonding/{bond_master}", hide=True).stdout
    slaves = re.findall(r"Slave Interface: (\S+)", content)

    if len(slaves) < 2:
        raise RuntimeError(
            f"{name}: bond {bond_master} has fewer than 2 slaves ({slaves})"
        )

    bond_ip = _iface_primary_ipv4(conn, bond_master)
    if not bond_ip:
        raise RuntimeError(f"{name}: no IPv4 address on bond master {bond_master}")

    return ServerProfile(
        name=name,
        mode=HaMode.BOND,
        links=(
            Link(iface=slaves[0], ip=""),
            Link(iface=slaves[1], ip=""),
        ),
        bond_master=bond_master,
        bond_ip=bond_ip,
    )


def _discover_sbr(conn: Connection, name: str) -> ServerProfile:
    addrs = _collect_iface_addrs(conn)
    rules = _collect_from_rules(conn)
    pair = _find_sbr_pair(addrs, rules)

    if pair is None:
        raise RuntimeError(
            f"{name}: could not detect bond or SBR HA "
            "(need 2 same-subnet interfaces with matching 'from <ip>' rules)"
        )

    (iface0, ip0), (iface1, ip1) = pair
    return ServerProfile(
        name=name,
        mode=HaMode.SBR,
        links=(Link(iface=iface0, ip=ip0), Link(iface=iface1, ip=ip1)),
    )


def _collect_iface_addrs(conn: Connection) -> list[tuple[str, ipaddress.IPv4Interface]]:
    result = conn.run("ip -json -4 addr show", warn=True, hide=True)
    if result.ok and result.stdout.strip():
        return _parse_json_addrs(json.loads(result.stdout))
    return _parse_text_addrs(conn.run("ip -4 addr show", hide=True).stdout)


def _parse_json_addrs(payload: list[dict]) -> list[tuple[str, ipaddress.IPv4Interface]]:
    entries: list[tuple[str, ipaddress.IPv4Interface]] = []
    for iface in payload:
        ifname = iface.get("ifname", "")
        if _ignore_iface(ifname):
            continue
        for info in iface.get("addr_info", []):
            if info.get("family") != "inet":
                continue
            local = info.get("local")
            prefix = info.get("prefixlen")
            if not local or prefix is None:
                continue
            entries.append((ifname, ipaddress.ip_interface(f"{local}/{prefix}")))
    return entries


def _parse_text_addrs(text: str) -> list[tuple[str, ipaddress.IPv4Interface]]:
    entries: list[tuple[str, ipaddress.IPv4Interface]] = []
    current_iface = ""
    for line in text.splitlines():
        head = line.split(":")[0].strip()
        if ": <" in line and not line.startswith(" "):
            current_iface = head
        if "inet " in line and current_iface and not _ignore_iface(current_iface):
            match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
            if match:
                ip_iface = ipaddress.ip_interface(f"{match.group(1)}/{match.group(2)}")
                entries.append((current_iface, ip_iface))
    return entries


def _collect_from_rules(conn: Connection) -> set[str]:
    result = conn.run("ip -json rule show", warn=True, hide=True)
    if result.ok and result.stdout.strip():
        return _parse_json_rules(json.loads(result.stdout))
    return _parse_text_rules(conn.run("ip rule show", hide=True).stdout)


def _parse_json_rules(payload: list[dict]) -> set[str]:
    sources: set[str] = set()
    for rule in payload:
        src = rule.get("src", "")
        if src and src != "all":
            sources.add(str(ipaddress.ip_interface(src).ip))
    return sources


def _parse_text_rules(text: str) -> set[str]:
    sources: set[str] = set()
    for line in text.splitlines():
        match = re.search(r"from (\d+\.\d+\.\d+\.\d+)", line)
        if match:
            sources.add(match.group(1))
    return sources


def _find_sbr_pair(
    addrs: list[tuple[str, ipaddress.IPv4Interface]],
    from_rules: set[str],
) -> tuple[tuple[str, str], tuple[str, str]] | None:
    by_subnet: dict[ipaddress.IPv4Network, list[tuple[str, str]]] = {}
    for iface, ip_iface in addrs:
        subnet = ip_iface.network
        by_subnet.setdefault(subnet, []).append((iface, str(ip_iface.ip)))

    candidates: list[tuple[tuple[str, str], tuple[str, str]]] = []
    for iface_ips in by_subnet.values():
        if len(iface_ips) < 2:
            continue
        for i, left in enumerate(iface_ips):
            for right in iface_ips[i + 1 :]:
                if left[0] == right[0]:
                    continue
                candidates.append((left, right))

    if not candidates:
        return None

    def score(pair: tuple[tuple[str, str], tuple[str, str]]) -> tuple[int, str]:
        (iface0, ip0), (iface1, ip1) = pair
        rule_hits = int(ip0 in from_rules) + int(ip1 in from_rules)
        return (rule_hits, f"{iface0}:{iface1}")

    return max(candidates, key=score)


def _iface_primary_ipv4(conn: Connection, iface: str) -> str | None:
    result = conn.run(f"ip -json -4 addr show dev {iface}", warn=True, hide=True)
    if result.ok and result.stdout.strip():
        payload = json.loads(result.stdout)
        if payload:
            for info in payload[0].get("addr_info", []):
                if info.get("family") == "inet" and info.get("local"):
                    return info["local"]

    result = conn.run(f"ip -4 addr show dev {iface}", warn=True, hide=True)
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", result.stdout)
    return match.group(1) if match else None


def _ignore_iface(ifname: str) -> bool:
    return ifname == "lo" or ifname.startswith(IGNORE_IFACE_PREFIXES)
