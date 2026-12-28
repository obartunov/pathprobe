# PathProbe V2 · CF 7283 binary experiment

We asked two questions. Can the patched backend and an external observer on
stock PostgreSQL record the same projected values ? How much planning time
does each collector add if neither writes JSON during planning ?

[Original experiment archive](PathProbe-Binary-V2.zip) · [Offline report in Russian](PathProbe-Binary-V2.html) · [Wire specification](../../tools/boundary/wire/FORMAT.md) · [Current SQL API](../../docs/technical/boundary-v2.md)

## What matched

All **18 combinations** of six cases and three optimized PostgreSQL builds
produced byte-identical PPBND001 streams from the two observers. The six cases
cover the [catalog query](../../skills/pathprobe/examples/binary/query.sql),
hash join disabled, selective filtering, parallel paths, a set-returning
function and an ordered join. There were 363 completed boundaries across
the 18 combinations, 900 including repeats. We checked nested completion
order, candidates, both ordered arrays, projected values against the earlier
JSON collector, and serialized plans against controls. Detailed exports were
compared at the ends of timing blocks. Intermediate iterations checked state.

These builds did **not** include CF 7283 v3. The original query has 15 V2
calls, 109 rows and 19,224 bytes including the header. The ordered case has
28 calls, 87 pathkey records and 132,216 bytes. The earlier 19 vs 22 V1
events in the [main example](../../README.md#same-explain-different-planning-history)
describe decisions on another pair of commits. A V2 boundary can contain
several decisions. Identical projected values cannot establish a rejection.

| Build | PostgreSQL commit | Build options |
|---|---|---|
| 18.7 | `0e333aa01722b1e77bf269987410cbe20076dd74` | GCC 14.2, -O2 -g1 |
| 19.0 | `24f73afbc6be9c3de782bb23230cf69e831e14f8` | same |
| master / 20devel | `9a96fa1fb5bb237355a81ae9580365c4193bb0fe` | same |

Assertions were off and symbols retained. Master denotes the pinned snapshot.
All timings below are from the archived prototype. The integration checks
use the same fixtures, without reusing the prototype timing results as
measurements of the new API.

## Native host · extra microseconds per planning call

| Build | Earlier in-hook JSON | Binary hooks | Binary interquartile range | Ratio of added times |
|---|---:|---:|---:|---:|
| 18 | 34.109 | 1.825 | 1.560–2.195 | 18.7× |
| 19 | 32.461 | 1.815 | 1.631–2.020 | 17.9× |
| master | 32.442 | 1.892 | 1.645–2.220 | 17.1× |

[Paired results in µs](paired-us.csv). Native `postgres --single`, parallel
planning off, VM stopped. Four runs per format and version, each with
400 warmups and 4,000 retained calls in ABBA/BAAB order. Each quartet
compares the two active calls against their own two inactive controls.
The table reports median paired differences over 4,000 quartets. The two
wrappers have different idle costs. The ratio measures the extra work of
capturing events, including memory management and representation changes.
It does not measure total query speedup or the cost of the new JSON wrapper.

## Linux guest · total planning time in milliseconds

| Build | Stock | Binary hooks | Binary eBPF | eBPF / hooks |
|---|---:|---:|---:|---:|
| 18 | 1.333 | 1.340 | 2.335 | 1.74× |
| 19 | 1.266 | 1.256 | 2.352 | 1.87× |
| master | 1.235 | 1.213 | 2.370 | 1.95× |

[Six cases in µs](summary-us.csv) · [Individual series](series-us.csv).
In the CSV, `hooks` is the old JSON collector, `wire` the binary hook,
`full` the binary eBPF observer and `count` a counters-only probe.
The timed interval covers `standard_planner`. Client traffic, export,
BPF map reset, loading and attaching are outside it. Median BPF load
and attach took about 30 and 199 ms respectively. The observer uses
five entry/return probe pairs. Even counting calls takes time.

The host did not expose BPF or KVM. The comparison ran inside Linux
6.12.117 on one emulated x86-64 CPU (QEMU TCG, BPF JIT on). Small negative
hook deltas in this guest are noise. Do not mix host and guest timings or
use the guest ratios to predict hardware overhead. Repeat on the target
machine before making a deployment decision.

## Recheck

Unpack the archive into an empty directory. From that directory run
the following with Python 3.11+ and the standard library.

```sh
sha256sum --quiet -c SHA256SUMS
python3 -B code/compare.py
python3 -B code/paired_stats.py
python3 -B code/test_decode.py
cmp results/master/cf/rows.bin results/master/cf/hook.bin
```

The archive preserves the original notes, source, exact inputs, logs and
checksum manifest as recorded before publication. Its separate `wire.so`
and `binary_lab` entry point belong to the prototype only. The current
extension builds the writer directly into `pathprobe.so`. For current
eBPF collection use the [standalone observer](../../tools/boundary/wire/README.md).

For the integrated implementation we rebuilt the extension and eBPF object
against all three installations. On all 18 cases, both the binary-only and
paired SQL calls matched the archived bytes, and the standalone JSON and
paired JSON outputs matched the earlier raw JSON. The rebuilt eBPF probes
on unpatched PostgreSQL matched the same streams. These checks cover
the stated fixtures only. A matching stream does not rule out a missing
probe or a shared error in the field projection.
