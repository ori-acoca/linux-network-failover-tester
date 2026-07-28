#!/usr/bin/env python3
"""Linux network failover tester (bond and SBR HA)."""

from __future__ import annotations

import argparse
import csv
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from config import MAX_WORKERS, SERVER_NAMES, SSH_USER, STATE_ORDER, load_servers_list
from discover import discover_server
from fabric import Connection
from models import TestResult
from report import print_summary_report
from runner import restore_links, test_pair
from scheduler import all_directed_pairs, build_batches


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="linux-network-failover-tester",
        description="Linux network failover tester for bond and SBR HA pairs.",
        epilog=(
            "Examples:\n"
            "  %(prog)s --pair srv-26-01 srv-34-01\n"
            "  %(prog)s --file servers.list\n"
            "  %(prog)s --file servers.list --pair srv-26-01 srv-34-01"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--servers-list",
        "--file",
        type=Path,
        dest="servers_list",
        metavar="FILE",
        help=(
            "File with one server hostname per line (# comments allowed). "
            "Required for full-matrix runs unless --servers is given."
        ),
    )
    parser.add_argument(
        "--servers",
        nargs="+",
        help=(
            "Server hostnames for a full-matrix run "
            "(overrides --file and the built-in default list)"
        ),
    )
    parser.add_argument(
        "--pair",
        nargs=2,
        metavar=("SRC", "DST"),
        help=(
            "Test one directed pair only; discovers just SRC and DST. "
            "No --file needed."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Discover topology and print the test plan without changing links",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=MAX_WORKERS,
        help=f"Parallel pair workers per batch (default: {MAX_WORKERS})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results") / f"run-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.csv",
        help="CSV output path",
    )
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="Discover and print server HA mode, then exit",
    )
    return parser.parse_args()


def resolve_server_names(args: argparse.Namespace) -> list[str]:
    if args.servers:
        return args.servers
    if args.servers_list:
        return load_servers_list(args.servers_list)
    return SERVER_NAMES


def resolve_discovery_names(args: argparse.Namespace) -> list[str]:
    if args.pair:
        return list(args.pair)
    return resolve_server_names(args)


def validate_pair(args: argparse.Namespace) -> None:
    if not args.pair:
        return
    if not (args.servers_list or args.servers):
        return
    allowed = set(resolve_server_names(args))
    missing = [host for host in args.pair if host not in allowed]
    if missing:
        raise ValueError(
            f"--pair hosts not in server list: {', '.join(missing)}"
        )


def discover_all(names: list[str]):
    profiles = {}
    for name in names:
        with Connection(name, user=SSH_USER) as conn:
            profile = discover_server(conn, name)
        profiles[name] = profile
        print(profile.describe())
    return profiles


def cleanup_all(profiles: dict) -> None:
    print("\nRestoring all links to up...")
    for profile in profiles.values():
        try:
            with Connection(profile.name, user=SSH_USER) as conn:
                restore_links(conn, profile)
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup
            print(f"  warning: {profile.name}: {exc}", file=sys.stderr)


def print_plan(profiles: dict, pairs: list[tuple[str, str]], batches: list) -> None:
    print(f"\nServers: {len(profiles)}")
    for profile in profiles.values():
        print(f"  {profile.describe()}")
    print(f"Directed pairs: {len(pairs)}")
    print(f"Batches: {len(batches)} (max {MAX_WORKERS} parallel pairs per batch)")
    print(f"States per pair: {len(STATE_ORDER) ** 2}")
    print(f"Total tests: {len(pairs) * len(STATE_ORDER) ** 2}")


def write_csv(path: Path, results: list[TestResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "batch",
                "source",
                "dest",
                "state_a",
                "state_b",
                "status",
                "detail",
                "latency_ms",
            ]
        )
        for row in results:
            writer.writerow(
                [
                    row.batch,
                    row.source,
                    row.dest,
                    row.state_a,
                    row.state_b,
                    row.status,
                    row.detail,
                    "" if row.latency_ms is None else f"{row.latency_ms:.2f}",
                ]
            )


def run_batches(
    profiles: dict,
    batches: list[list[tuple[str, str]]],
    workers: int,
) -> list[TestResult]:
    all_results: list[TestResult] = []

    for batch_idx, batch in enumerate(batches, start=1):
        print(f"\nBatch {batch_idx}/{len(batches)}: {batch}")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(
                    test_pair,
                    profiles[src],
                    profiles[dst],
                    batch_idx,
                    STATE_ORDER,
                ): (src, dst)
                for src, dst in batch
            }
            for future in as_completed(futures):
                src, dst = futures[future]
                try:
                    results = future.result()
                except Exception as exc:
                    print(f"  ERROR {src} -> {dst}: {exc}", file=sys.stderr)
                    raise
                for row in results:
                    tag = row.status
                    print(
                        f"  [{tag}] {row.source} -> {row.dest} "
                        f"A={row.state_a} B={row.state_b} {row.detail}"
                    )
                all_results.extend(results)

    return all_results


def main() -> int:
    args = parse_args()
    try:
        validate_pair(args)
        discover_names = resolve_discovery_names(args)
    except (FileNotFoundError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2

    print("Discovering HA topology...")
    profiles = discover_all(discover_names)

    if args.discover_only:
        return 0

    if args.pair:
        src, dst = args.pair
        pairs = [(src, dst)]
        batches = [pairs]
    else:
        names = resolve_server_names(args)
        pairs = all_directed_pairs(names)
        batches = build_batches(pairs)

    print_plan(profiles, pairs, batches)

    if args.dry_run:
        print("\nDry run — no link changes made.")
        return 0

    try:
        results = run_batches(profiles, batches, args.workers)
    except KeyboardInterrupt:
        cleanup_all(profiles)
        print("\nInterrupted.", file=sys.stderr)
        return 130

    write_csv(args.output, results)
    print_summary_report(results, profiles, output_path=args.output)

    return 1 if any(r.status == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
