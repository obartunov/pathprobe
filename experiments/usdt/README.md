# PostgreSQL planner USDT overhead

[Download the Linux kit](https://raw.githubusercontent.com/obartunov/pathprobe/main/experiments/usdt/PathProbe-USDT-Linux.zip) · [Standalone Python driver](pg-usdt-bench.py) · [PG18 patch](pathprobe-usdt-pg18.patch) · [PG19 and master patch](pathprobe-usdt.patch)

This experiment measures the planning cost of adding three static probes to
PostgreSQL and attaching a Linux eBPF observer. It runs independently of the
PathProbe extension. The driver embeds both patches, SQL and collector sources.
The ZIP contains the same driver and patches, a Russian guide and the license.

| PostgreSQL probe | Observation |
|---|---|
| `path-rejected` | Candidate and competing path when `add_path` rejects a candidate |
| `base-paths-ready` | Base relation after the pathlist hook, before gathering partial paths |
| `join-path-skipped` | Failed precheck in the ordinary nestloop, mergejoin or hashjoin path builder |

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
and a three-way catalog join. The driver does not apply the CF patch.
It checks plan shape and event counts. It measures server-reported planning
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
