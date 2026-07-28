# Linux Network Failover Tester

Automated failover testing for Linux servers with dual-link high availability — **bond** (802.3ad / active-backup) or **SBR** (source-based routing with two same-subnet interfaces).

The tool SSHes into each server, discovers its HA mode and link topology, then exercises every directed server pair across all link-up/down combinations. It verifies connectivity with `ping`, restores links after each test, and writes a CSV plus a Rich terminal summary.

## Requirements

- Python 3.10+
- Passwordless SSH to target servers as `root` (see `SSH_USER` in `config.py`)
- Target servers must expose:
  - **Bond:** `/proc/net/bonding/*` with at least two slaves and an IPv4 on the bond master
  - **SBR:** two non-virtual interfaces on the same subnet, ideally with matching `ip rule … from <ip>` entries
- `ping` available on source hosts

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Dependencies: [Fabric](https://www.fabfile.org/) (SSH) and [Rich](https://rich.readthedocs.io/) (terminal report).

## Quick start

Discover topology only (no link changes):

```bash
python linux-network-failover-tester.py --discover-only --pair srv-26-01 srv-34-01
```

Test one directed pair:

```bash
python linux-network-failover-tester.py --pair srv-26-01 srv-34-01
```

Full matrix from a server list:

```bash
python linux-network-failover-tester.py --file servers.list
```

Dry run (discover + print plan, no link changes):

```bash
python linux-network-failover-tester.py --file servers.list --dry-run
```

## Server list

Provide hostnames in one of three ways (first match wins):

1. **`--servers`** — space-separated hostnames on the command line
2. **`--file` / `--servers-list`** — one hostname per line (`#` comments allowed), e.g. `servers.list`
3. **Built-in default** — `SERVER_NAMES` in `config.py`

With `--pair`, only the two named hosts are discovered and tested; a server list is optional (used to validate that both hosts are allowed).

## CLI reference

| Option | Description |
|--------|-------------|
| `--pair SRC DST` | Test a single directed pair; discovers only SRC and DST |
| `--file FILE`, `--servers-list FILE` | Server list file for a full-matrix run |
| `--servers HOST …` | Server hostnames for a full-matrix run (overrides `--file`) |
| `--discover-only` | Print discovered HA mode per server and exit |
| `--dry-run` | Print test plan without changing links |
| `--workers N` | Parallel pair workers per batch (default: `3`) |
| `--output PATH` | CSV path (default: `results/run-YYYYMMDD-HHMMSS.csv`) |

Run `python linux-network-failover-tester.py --help` for full usage.

## How it works

### Discovery

For each server, the tool:

1. Checks for a Linux bond with ≥2 slaves → **bond** mode (pings the bond master IP)
2. Otherwise finds two same-subnet interfaces with source-based routing rules → **SBR** mode (pings per-link IPs)

### Link states

Each server has two links (bond slaves or SBR interfaces). States are named by which links are **up**:

| State | Link 0 | Link 1 |
|-------|--------|--------|
| `UU`  | up     | up     |
| `DU`  | down   | up     |
| `UD`  | up     | down   |
| `DD`  | down   | down   |

For each directed pair `(source → dest)`, all **16** combinations `(state_a, state_b)` are tested sequentially on that pair.

After each link change (and after restore), the tool **polls bond state** until the desired layout is stable — admin up/down matches, bond MII is up when at least one link should carry traffic, and LACP port count is unchanged for two consecutive polls (or until timeout).

### Connectivity expectations

| Result | Meaning |
|--------|---------|
| **PASS** | Ping succeeded when at least one link is up on each side |
| **FAIL** | Ping failed when connectivity was expected |
| **EXPECTED** | Either side is `DD` (both links down) — unreachable by design |

Bond↔bond tests ping the destination bond IP. Mixed or SBR↔SBR tests try every combination of up source/destination link IPs and pass if any path works.

### Parallelism

Full-matrix runs schedule **directed pairs** `(A→B, A→C, …)` into batches so no server appears twice in the same batch. Up to `--workers` pairs run in parallel within each batch. Pairs inside a batch do not share hosts, avoiding conflicting `ip link set` operations.

### Cleanup

Links are restored to **up** after each individual test, then the tool waits for bond/LACP to reconverge before the next state. On `Ctrl+C`, the tool attempts to restore all discovered servers before exiting.

## Output

### CSV

Written to `--output` (default under `results/`). Columns:

`batch`, `source`, `dest`, `state_a`, `state_b`, `status`, `detail`, `latency_ms`

### Terminal report

After a run, a Rich summary includes:

- Overall pass/fail verdict and pass rate (excluding EXPECTED rows)
- Discovered topology per server
- Per-pair pass/fail counts
- Failure details and state matrix (all pairs if ≤5, otherwise failing pairs only)
- Latency stats for passing tests

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | All meaningful tests passed (or `--discover-only` / `--dry-run`) |
| `1` | At least one **FAIL** result |
| `2` | Invalid arguments or missing/empty server list |
| `130` | Interrupted (`Ctrl+C`) |

## Configuration

Edit `config.py` to tune defaults:

| Constant | Default | Purpose |
|----------|---------|---------|
| `SERVER_NAMES` | 6 hosts | Fallback server list |
| `SSH_USER` | `root` | SSH login user |
| `BOND_READY_TIMEOUT_SEC` | `30` | Max wait for bond/LACP to reach desired link layout |
| `BOND_READY_POLL_INTERVAL_SEC` | `0.5` | Poll interval while waiting for bond readiness |
| `BOND_READY_STABLE_POLLS` | `2` | Consecutive matching polls required before proceeding |
| `PING_RETRY_WAIT_SEC` | `3` | Pause before one retry when ping fails |
| `PING_COUNT` | `3` | Pings per check |
| `PING_TIMEOUT_SEC` | `2` | Per-ping timeout (seconds) |
| `MAX_WORKERS` | `3` | Default `--workers` value |

## Project layout

```
linux-network-failover-tester.py   # CLI entry point
bond_wait.py                         # Poll until bond/LACP matches desired link layout
config.py                          # Constants and server list loader
discover.py                        # Bond / SBR topology discovery
models.py                          # ServerProfile, TestResult, etc.
runner.py                          # Link control, ping, per-pair test loop
scheduler.py                       # Directed pairs and conflict-free batches
report.py                          # Rich summary and CSV reload helper
servers.list                       # Example server list
requirements.txt
results/                           # CSV output (gitignored)
```

## Notes

- This tool **brings network interfaces up and down** on production-like HA hosts. Use `--dry-run` or `--discover-only` first, and coordinate with your team before running against shared infrastructure.
- SSH host keys and authentication must be configured outside this tool (e.g. `~/.ssh/config`, agent forwarding, or keys in `authorized_keys`).
