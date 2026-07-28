"""Rich summary report for failover test results."""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from rich import box
from rich.console import Console, Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from config import STATE_ORDER
from models import TestResult

if TYPE_CHECKING:
    from models import ServerProfile

TOOL_NAME = "linux-network-failover-tester"

STATUS_LABEL = {
    "PASS": "PASS",
    "FAIL": "FAIL",
    "EXPECTED": "EXP",
}

STATUS_STYLE = {
    "PASS": "bold green",
    "FAIL": "bold red",
    "EXPECTED": "dim",
}


@dataclass(frozen=True)
class PairSummary:
    source: str
    dest: str
    total: int
    passed: int
    failed: int
    expected: int

    @property
    def meaningful(self) -> int:
        return self.total - self.expected

    @property
    def pass_rate(self) -> float | None:
        if self.meaningful == 0:
            return None
        return 100.0 * self.passed / self.meaningful


def print_summary_report(
    results: list[TestResult],
    profiles: dict[str, ServerProfile],
    *,
    output_path: Path | None = None,
    console: Console | None = None,
) -> None:
    console = console or Console()
    sections = build_report_sections(results, profiles, output_path=output_path)
    console.print()
    for section in sections:
        console.print(section)
        console.print()


def build_report_sections(
    results: list[TestResult],
    profiles: dict[str, ServerProfile],
    *,
    output_path: Path | None = None,
) -> list[RenderableType]:
    counts = _count_statuses(results)
    failures = [row for row in results if row.status == "FAIL"]
    pair_summaries = _summarize_pairs(results)
    overall_ok = not failures

    return [
        _build_header_panel(counts, overall_ok, output_path),
        _build_overview_table(results, counts, pair_summaries),
        _build_topology_table(profiles),
        _build_pair_overview_table(pair_summaries),
        _build_failures_panel(failures),
        _build_state_matrix_section(results, pair_summaries),
        _build_latency_table(results),
    ]


def _count_statuses(results: list[TestResult]) -> dict[str, int]:
    counts = {"PASS": 0, "FAIL": 0, "EXPECTED": 0}
    for row in results:
        counts[row.status] = counts.get(row.status, 0) + 1
    return counts


def _summarize_pairs(results: list[TestResult]) -> list[PairSummary]:
    grouped: dict[tuple[str, str], list[TestResult]] = defaultdict(list)
    for row in results:
        grouped[(row.source, row.dest)].append(row)

    summaries: list[PairSummary] = []
    for (source, dest), rows in sorted(grouped.items()):
        counts = _count_statuses(rows)
        summaries.append(
            PairSummary(
                source=source,
                dest=dest,
                total=len(rows),
                passed=counts["PASS"],
                failed=counts["FAIL"],
                expected=counts["EXPECTED"],
            )
        )
    return summaries


def _meaningful_pass_rate(counts: dict[str, int]) -> float | None:
    meaningful = counts["PASS"] + counts["FAIL"]
    if meaningful == 0:
        return None
    return 100.0 * counts["PASS"] / meaningful


def _build_header_panel(
    counts: dict[str, int],
    overall_ok: bool,
    output_path: Path | None,
) -> Panel:
    meaningful = counts["PASS"] + counts["FAIL"]
    pass_rate = _meaningful_pass_rate(counts)

    if overall_ok:
        verdict = Text("ALL CHECKS PASSED", style="bold white on green")
    else:
        verdict = Text(f"{counts['FAIL']} FAILURE(S) DETECTED", style="bold white on red")

    subtitle = Text.assemble(
        (f"{counts['PASS']} passed", "green"),
        " · ",
        (f"{counts['FAIL']} failed", "red" if counts["FAIL"] else "dim"),
        " · ",
        (f"{counts['EXPECTED']} expected", "dim"),
    )
    if pass_rate is not None:
        subtitle.append(f" · {pass_rate:.0f}% pass rate", style="cyan")

    lines = [
        verdict,
        subtitle,
        Text(
            f"Evaluated {meaningful} meaningful failover scenarios "
            f"({counts['EXPECTED']} expected-unreachable skipped)",
            style="dim",
        ),
    ]
    if output_path is not None:
        lines.append(Text(f"CSV: {output_path}", style="dim italic"))

    lines.append(
        Text(
            datetime.now(timezone.utc).strftime("Generated %Y-%m-%d %H:%M:%S UTC"),
            style="dim",
        )
    )

    return Panel(
        Group(*lines),
        title=f"[bold]{TOOL_NAME}[/bold]",
        border_style="green" if overall_ok else "red",
        padding=(1, 2),
    )


def _build_overview_table(
    results: list[TestResult],
    counts: dict[str, int],
    pair_summaries: list[PairSummary],
) -> Panel:
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column("Metric", style="bold")
    table.add_column("Value")

    pairs_with_failures = sum(1 for pair in pair_summaries if pair.failed)
    pass_rate = _meaningful_pass_rate(counts)

    table.add_row("Total tests", str(len(results)))
    table.add_row("Server pairs", str(len(pair_summaries)))
    table.add_row("Passed", Text(str(counts["PASS"]), style="green"))
    table.add_row("Failed", Text(str(counts["FAIL"]), style="red" if counts["FAIL"] else "dim"))
    table.add_row("Expected unreachable", Text(str(counts["EXPECTED"]), style="dim"))
    if pass_rate is not None:
        table.add_row("Pass rate", Text(f"{pass_rate:.1f}%", style="cyan"))
    table.add_row(
        "Pairs with failures",
        Text(str(pairs_with_failures), style="red" if pairs_with_failures else "green"),
    )

    return Panel(table, title="Run overview", border_style="blue")


def _build_topology_table(profiles: dict[str, ServerProfile]) -> Panel:
    table = Table(box=box.ROUNDED, show_lines=False)
    table.add_column("Server", style="bold")
    table.add_column("Mode")
    table.add_column("Link 0")
    table.add_column("Link 1")
    table.add_column("Reachable IP")

    for name in sorted(profiles):
        profile = profiles[name]
        if profile.mode.value == "bond":
            link0 = profile.link0.iface
            link1 = profile.link1.iface
            reachable = profile.bond_ip or "-"
        else:
            link0 = f"{profile.link0.iface} ({profile.link0.ip})"
            link1 = f"{profile.link1.iface} ({profile.link1.ip})"
            reachable = f"{profile.link0.ip}, {profile.link1.ip}"

        table.add_row(name, profile.mode.value, link0, link1, reachable)

    return Panel(table, title="Discovered topology", border_style="blue")


def _build_pair_overview_table(pair_summaries: list[PairSummary]) -> Panel:
    table = Table(box=box.ROUNDED)
    table.add_column("Source", style="bold")
    table.add_column("Destination", style="bold")
    table.add_column("Pass", justify="right", style="green")
    table.add_column("Fail", justify="right", style="red")
    table.add_column("Expected", justify="right", style="dim")
    table.add_column("Pass rate", justify="right")

    for pair in pair_summaries:
        rate = pair.pass_rate
        rate_text = Text(f"{rate:.0f}%" if rate is not None else "-", style="cyan")
        if pair.failed:
            rate_text.stylize("bold red")

        table.add_row(
            pair.source,
            pair.dest,
            str(pair.passed),
            str(pair.failed),
            str(pair.expected),
            rate_text,
        )

    return Panel(table, title="Results by pair", border_style="blue")


def _build_failures_panel(failures: list[TestResult]) -> Panel:
    if not failures:
        return Panel(
            Text("No unexpected connectivity failures.", style="green"),
            title="Failures",
            border_style="green",
        )

    table = Table(box=box.ROUNDED, expand=True)
    table.add_column("Source", style="bold")
    table.add_column("Destination", style="bold")
    table.add_column("State A")
    table.add_column("State B")
    table.add_column("Detail")

    for row in failures:
        table.add_row(
            row.source,
            row.dest,
            Text(row.state_a, style="yellow"),
            Text(row.state_b, style="yellow"),
            row.detail,
        )

    return Panel(
        table,
        title=f"Failures ({len(failures)})",
        border_style="red",
    )


def _build_state_matrix_section(
    results: list[TestResult],
    pair_summaries: list[PairSummary],
) -> Panel:
    grouped: dict[tuple[str, str], dict[tuple[str, str], TestResult]] = defaultdict(dict)
    for row in results:
        grouped[(row.source, row.dest)][(row.state_a, row.state_b)] = row

    if len(pair_summaries) <= 5:
        selected = pair_summaries
        title = "State matrix"
    else:
        selected = [pair for pair in pair_summaries if pair.failed]
        title = f"State matrix · failing pairs ({len(selected)})"

    matrices: list[RenderableType] = []
    for pair in selected:
        key = (pair.source, pair.dest)
        if key not in grouped:
            continue
        matrices.append(
            _build_pair_state_matrix(pair.source, pair.dest, grouped[key])
        )

    if not matrices:
        message = (
            "All pairs passed — no failing state matrix to display."
            if pair_summaries
            else "No state matrix data."
        )
        return Panel(Text(message, style="dim"), title=title, border_style="blue")

    if len(selected) == 1:
        pair = selected[0]
        title = f"State matrix · {pair.source} → {pair.dest}"

    return Panel(Group(*matrices), title=title, border_style="blue")


def _build_pair_state_matrix(
    source: str,
    dest: str,
    by_state: dict[tuple[str, str], TestResult],
) -> Table:
    table = Table(
        box=box.SIMPLE_HEAD,
        show_edge=False,
        pad_edge=False,
        title=f"{source} → {dest}" if len(by_state) <= 16 else None,
    )
    table.add_column("A \\ B", style="bold")
    for state_b in STATE_ORDER:
        table.add_column(state_b, justify="center")

    for state_a in STATE_ORDER:
        cells = [Text(state_a, style="bold")]
        for state_b in STATE_ORDER:
            row = by_state.get((state_a, state_b))
            if row is None:
                cells.append(Text("-", style="dim"))
            else:
                cells.append(_status_cell(row))
        table.add_row(*cells)

    return table


def _status_cell(row: TestResult) -> Text:
    label = STATUS_LABEL[row.status]
    text = Text(label, style=STATUS_STYLE[row.status])
    if row.status == "PASS" and row.latency_ms is not None:
        text.append(f"\n{row.latency_ms:.2f}ms", style="dim")
    return text


def _build_latency_table(results: list[TestResult]) -> Panel:
    latencies = [
        row.latency_ms for row in results if row.status == "PASS" and row.latency_ms is not None
    ]

    if not latencies:
        return Panel(
            Text("No latency samples for passing tests.", style="dim"),
            title="Latency",
            border_style="blue",
        )

    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False)
    table.add_column("Metric", style="bold")
    table.add_column("Value", justify="right")

    table.add_row("Samples", str(len(latencies)))
    table.add_row("Min", f"{min(latencies):.2f} ms")
    table.add_row("Avg", f"{sum(latencies) / len(latencies):.2f} ms")
    table.add_row("Max", f"{max(latencies):.2f} ms")

    return Panel(table, title="Latency (passing tests)", border_style="blue")


def load_results_from_csv(path: Path) -> list[TestResult]:
    results: list[TestResult] = []
    with path.open(newline="") as fh:
        for row in csv.DictReader(fh):
            latency_raw = row.get("latency_ms", "").strip()
            latency = float(latency_raw) if latency_raw else None
            results.append(
                TestResult(
                    batch=int(row["batch"]),
                    source=row["source"],
                    dest=row["dest"],
                    state_a=row["state_a"],
                    state_b=row["state_b"],
                    status=row["status"],
                    detail=row["detail"],
                    latency_ms=latency,
                )
            )
    return results
