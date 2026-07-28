"""Data models for discovered server HA topology."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class HaMode(str, Enum):
    BOND = "bond"
    SBR = "sbr"


@dataclass(frozen=True)
class Link:
    iface: str
    ip: str  # empty for bond slaves; set for SBR link IPs


@dataclass(frozen=True)
class ServerProfile:
    name: str
    mode: HaMode
    links: tuple[Link, Link]
    bond_master: str | None = None  # bond mode: master iface with the service IP
    bond_ip: str | None = None  # bond mode: reachable IP on the bond

    @property
    def link0(self) -> Link:
        return self.links[0]

    @property
    def link1(self) -> Link:
        return self.links[1]

    def describe(self) -> str:
        if self.mode is HaMode.BOND:
            return (
                f"{self.name}: bond ({self.bond_master}={self.bond_ip}, "
                f"slaves {self.link0.iface}/{self.link1.iface})"
            )
        return (
            f"{self.name}: sbr ({self.link0.iface}={self.link0.ip}, "
            f"{self.link1.iface}={self.link1.ip})"
        )


@dataclass(frozen=True)
class TestResult:
    batch: int
    source: str
    dest: str
    state_a: str
    state_b: str
    status: str  # PASS | FAIL | EXPECTED
    detail: str
    latency_ms: float | None = None
