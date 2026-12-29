# PostgreSQL planner USDT overhead

[Download the Linux kit](https://raw.githubusercontent.com/obartunov/pathprobe/main/experiments/usdt/PathProbe-USDT-Linux.zip) · [Standalone Python driver](pg-usdt-bench.py) · [PG18 patch](pathprobe-usdt-pg18.patch) · [PG19 and master patch](pathprobe-usdt.patch)

## Why add probes when eBPF works on stock PostgreSQL ?

**Which path rejected the nested loop ?** In the [CF 7283 example](../../README.md#same-explain-different-planning-history),
both builds show a Hash Left Join. The recorded V1 traces distinguish three
decisions hidden by that result.

* [Before CF 7283](../../skills/pathprobe/examples/cf7283/base/v1.json), events
  11 and 12 are failed nested-loop prechecks. Neither attempt produced a Path
  to pass to `add_path()`.
* [With v3](../../skills/pathprobe/examples/cf7283/v3/v1.json), event 13 says
  that Merge Join P6 rejected Nested Loop P8. At event 16 Hash Join P12
  displaced P6. Attributing the rejection to the eventual winner would be wrong.

The [stock V2 observer](../../tools/boundary/wire/README.md) records ordered
lists at function entry and return. A list difference exposes a displacement.
If a candidate leaves the list unchanged, several existing paths may still be
present. The difference alone cannot identify the one that stopped the search.

### What the patch adds

USDT (user-space statically defined tracing) gives these moments names in
PostgreSQL's existing tracing provider. Apply **one** source variant, PG18
or PG19/master. Both add the same three events at five call sites.

| Event | Why this point matters | What the observer receives |
|---|---|---|
| `path-rejected` | Record the exact pair once when `add_path()` breaks out of its loop, before the candidate can be freed. | Relation, candidate and the old path that stopped the search. |
| `join-path-skipped` | Catch attempts that never reach `add_path()`. Each ordinary nestloop, mergejoin and hashjoin precheck has its own failure branch. | Join relation, method, cost workspace and required outer relations, before cleanup. |
| `base-paths-ready` | Match V1's `survived` snapshot just after the pathlist hook. By function return a Gather may already have changed the list. | Planner root and base relation at that instant. |

For example, with low parallel costs our `pg_class` join had only a Seq Scan
at the V1 snapshot. At return the list contained Gather and Seq Scan. Counting
both as survivors of the earlier step would put Gather before its creation.

### Why put these three points in core ?

We could recover the same information on the tested stock builds by locating
instructions inside optimized functions. That approach depended on instruction
offsets, registers and stack layout. In a control using Clang at `-O2`, the
symbol `compare_path_costs_fuzzily` still existed, but the main comparison had
been inlined. Probing that symbol missed the competitor in 71 of 96 rejections
on the tested master build. A named probe at the decision avoids that guess.

The remaining four attachments use entry and return of `add_path()` and
`add_paths_to_joinrel()`. PostgreSQL supplies live pointers only at probe time.
eBPF reads the objects, tracks path identities and records the evidence outside
the planner. The observer still needs matching structure layouts. The patch
adds no SQL functions, GUCs, planner callbacks or path injection. It leaves
the planner's choice rules unchanged.

This is a small interface for **direct observation**. We have no proof that
three is the minimum. In a separate validation, a decoder matched the V1
`events` and `paths` arrays in 55 SQL/GUC cases on each of six builds
(PG18, PG19 and master with GCC and Clang). These checks covered ordinary
planner paths on the test corpus. The [hook-based extension](../../patches/APPLYING.md)
is still needed for hypothetical indexes and the SQL API.

### What the benchmark asks

What does a server built with these probes pay when nobody is listening ?
What does one backend pay for counters or for graph capture ? This driver
measures those costs. It uses the catalog query from the example on the
chosen revision. It does not install CF 7283 v3 or replay the V1 comparison.

## Run on Linux x86-64

Use a trusted local PostgreSQL Git checkout and a new private build directory.
Python 3.9+ and SystemTap SDT (including `dtrace`) are required. Active tracing
also needs a kernel with uprobes, USDT support and `bpf_loop`, libbpf and Clang
with a BPF backend. Example dependencies on Debian are below.

```sh
sudo apt install build-essential git python3 perl bison flex zlib1g-dev systemtap-sdt-dev clang libbpf-dev libelf-dev linux-libc-dev
```

From this directory, run the build as a regular user. The first command checks
the build and inactive probes. The second run reuses the binaries for the full
benchmark. Omit `sudo -v` and `--sudo-bpf` if you already have tracing privileges.

```sh
python3 pg-usdt-bench.py --src ~/pg/postgres --out ~/pp-master --quick --off-only
sudo -v
python3 pg-usdt-bench.py --reuse ~/pp-master --sudo-bpf
```

Only the locally built observer runs via `sudo -n`. Review the sources before
granting privileges. Use `python3 pg-usdt-bench.py --extract ./sources` to
inspect them in a new directory. Keep the build directory private and in place.

The default revision is the committed HEAD. Use `--rev origin/REL_18_STABLE`,
`--rev origin/REL_19_STABLE` or `--rev origin/master` with `--src` and distinct
output directories for locally available refs. The script selects the patch
automatically. It builds from a Git archive, without modifying the checkout
or using an existing server. Both builds use `-O2 -g1 --enable-dtrace`.
Each run starts single-user backends on a copy of a fresh cluster.

## Read the results

| Comparison | Cost measured |
|---|---|
| baseline to traced | Adding the patch with no observer attached |
| OFF to USDT | Attaching all three probes, reading arguments and counting hits |
| OFF to FULL | Attaching those probes plus entry/return probes on two functions, walking the graph and writing binary records into BPF maps |

The last two comparisons use the same patched backend. The workload covers
a catalog key lookup, the [CF 7283 query](../../README.md#same-explain-different-planning-history)
and a three-way catalog join. The driver checks plan shape and event counts. It measures server-reported planning
time only, excluding execution, attachment, map reset and offline processing.
FULL is a bounded experimental collector. The test does not establish V1 parity.

Each run writes `run-*/summary.csv` with paired differences in microseconds
and percent, raw samples in separate CSV files, `run.json` with metadata and
counters, and `plans.json`. A full run uses 18 blocks of 24 warmups and 240
measurements per query and mode, trimming 10% at each end within each block.
The percentage is the median paired change. The interval assumes independent
blocks. Use `--quick` only for smoke tests. Exit code 2 means the inactive
results were saved but active measurements did not complete.

Patches were checked on PG18 `ff95c76`, PG19 `29f725a` and master (20devel)
`bd97ae1`. Active smoke tests used Linux 6.12 under QEMU TCG. The CF query
produced three hits per probe in each tested build. Measure performance on
native hardware. The separate sudo launcher was not tested in the guest.
