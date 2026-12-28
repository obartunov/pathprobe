# CF 7283 SQL · original query on 20devel

PostgreSQL `9a96fa1fb5bb237355a81ae9580365c4193bb0fe` without CF 7283 v3,
optimized build. The archived master/cf case has hash join enabled.
`trace.bin` is the eBPF stream from stock PostgreSQL, byte-identical to
the binary hook stream. `layout.h` is the matching generated field layout.
`raw.json` and `control.json` are the earlier hook observer's enabled and
disabled reference runs on the patched server. These independent references
were checked against the new paired SQL output. Only new `capture.py --v2`
directories use a single planning call for both enabled representations.

The stream contains 15 boundaries (10 add_path, 3 set_rel_pathlist and
2 SS_charge_for_initplans), 109 rows and 19,224 bytes. Verify all 30
ordered array diffs. Tag values belong to this build. The separate V1
demo uses other revisions and asks about individual planner decisions.

In the optimized benchmark the binary hook added a median 1.892 µs per
plan on this host build, compared with 32.442 µs for the old JSON hook.
The guest eBPF / binary hook ratio was 1.95× for total planning time in
QEMU TCG. See the [experiment](https://github.com/obartunov/pathprobe/tree/main/experiments/binary-v2)
for PG18 and PG19, raw evidence and limits.
