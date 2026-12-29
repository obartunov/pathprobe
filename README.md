# pathprobe: path-level planner observability

PathProbe records which paths PostgreSQL considered, which it rejected
and which were displaced by a later candidate. It can also inject
hypothetical indexes and follow their paths through the same competition.

## Same EXPLAIN, different planning history

**Did the optimizer patch change anything?** Try this query on the system
catalogs before and after [CF 7283 v3](https://commitfest.postgresql.org/patch/7283/),
which allows subquery pull-up past inlineable CTEs. No test tables are needed.

```sql
EXPLAIN (COSTS OFF)
SELECT s.oid, t.oid
FROM pg_catalog.pg_class s
LEFT JOIN (
    WITH c AS (SELECT oid FROM pg_catalog.pg_type)
    SELECT * FROM c
) t ON t.oid = s.reltype;
```

On the two recorded PostgreSQL 20devel builds the output matched byte for byte.

```text
Hash Left Join
  Hash Cond: (s.reltype = pg_type.oid)
  ->  Seq Scan on pg_class s
  ->  Hash
        ->  Seq Scan on pg_type
```

**The index-backed nested loop lost before the winning hash join even
entered the competition.** Here is what the two PathProbe V1 traces show.

| Observation | [Parent · 19 events](skills/pathprobe/examples/cf7283/base/v1.json) | [v3 · 22 events](skills/pathprobe/examples/cf7283/v3/v1.json) |
| --- | --- | --- |
| Plain index-only scan on `pg_type_oid_index` | Rejected by a sequential scan (`#2`) | Accepted (`#4`) |
| Scan parameterized by `s` | Not observed | Accepted (`#5`), used under `Memoize` |
| Nested loop with that inner input | Not observed | Rejected by a merge join (`#13`) |
| Merge join | Displaced (`#14`) | Displaced by a hash join (`#16`) |
| Selected plan from EXPLAIN | Hash Left Join | Hash Left Join |

In v3, nested loop **P8** used **P9** (Memoize) over **P4** (Index Only
Scan). Event **`#13`** links P8 (103.26) to the path that rejected it,
Merge Join **P6** (98.60). Event **`#16`** links P6 to the path that
displaced it, Hash Join **P12** (49.79), accepted at `#15`.
These are planner cost estimates. The full JSON plans differ in total
cost (54.49 to 49.79) and `Inner Unique` (false to true).

[Download the interactive report](https://raw.githubusercontent.com/obartunov/pathprobe/main/docs/examples/PathProbe-CF7283.html)
and open it locally, or **replay the evidence offline** with Python 3.9+ from this checkout.

```sh
python3 -B skills/pathprobe/scripts/cf7283.py --html cf7283.html
```

Click `#13` and `#16` in the viewer to inspect the raw events. Two
more runs show what happens when hash joins are disabled or a selective
filter is added. The [case notes](skills/pathprobe/examples/cf7283/README.md)
include exact revisions, controls and reproduction instructions.
[Build PathProbe on PostgreSQL 18, 19 or master](patches/APPLYING.md).

## Reading a trace

Four rules run through the whole output:

```text
Injected is not generated.
Generated is not accepted.
Accepted is not survived.
Missing observation is not a planner state.
```

`pathprobe` is a measuring instrument.  Observation mode does not change the
planner search.  Propose and hypo modes run counterfactual planning inside the
probe; they do not persist objects or execute proposed paths.

## A second example with one planner switch

For a two-table join, `EXPLAIN` shows a hash join over two sequential scans.
`pathprobe` on the same query shows that merge and nested loop joins were
built, accepted into the pathlist and then displaced; that other join paths
were rejected or skipped by precheck; that a parameterized index scan
survived at the base relation but no join using it won.  With
`enable_mergejoin = off` it reports merge join as `excluded`, where `EXPLAIN`
shows only its absence.  See [example 1](docs/examples/01-explain-is-not-enough.md).

## Try the PathProbe skill offline

The [PathProbe skill](skills/pathprobe/SKILL.md) includes the CF 7283 replay above. It gives an agent a way
to investigate a planner decision and show the events behind its answer.
You can also run the same Python tools directly.

Why did an index disappear from a join plan? Replay three recorded runs
of the same query. In two runs the final plan tree is identical. In one,
a merge join using the index was accepted and later displaced. In the
other, merge join was excluded before a path was built.

From the repository root, use Python 3.9 or later and its standard library.
The saved traces are enough to run this example.

```sh
out=$(mktemp -d)
python3 -B skills/pathprobe/scripts/study.py \
  skills/pathprobe/examples/base \
  skills/pathprobe/examples/merge-off \
  skills/pathprobe/examples/hash-off \
  --index ex1_orders_customer_idx \
  --html "$out/joins.html" > "$out/joins.json"
printf '%s\n' "$out/joins.html"
```

Open the printed file in a browser to follow each path and its competitors.
The [skill guide](docs/user/pathprobe-skill.md) walks through the evidence,
hypothetical indexes, V2 snapshots and a new experiment on a local lab
server. See [the example prompt](docs/user/pathprobe-skill.md#use-the-skill-with-an-agent)
to run this investigation with an agent.

## What pathprobe observes

```text
observation   pathprobe(query), pathprobe_json(query), EXPLAIN with
              pathprobe.explain = on: real planner path events
propose       pathprobe_propose[_json](query, spec): inject a diagnostic
              CustomPath and report its fate
hypo/advisor  same functions: hypothetical indexes (hypo_indexes, hypo_sql)
              or advisor-derived ones, and the fate of each
```

Event kinds: `excluded`, `skipped`, `rejected`, `accepted`, `displaced`,
`removed`, `survived`.  `displaced` means pushed out of the pathlist by a
path `add_path()` accepted, `removed` by one it then rejected.  Every event has a sequence number, the relation, the path type
and, for proposed and hypothetical paths, a label.  In JSON each path has a
`path_id`, DISPLACED events name their displacer, REJECTED events their
dominator, and `paths[]` gives the child edges of join, wrapper and
multi-input paths, so the path graph can be read without inferring it from
costs or event order.

## Current advisor scope

```text
The advisor is not a workload advisor.
It does not search the index design space.
It tries a small fixed family of simple btree candidates for one query.
pathprobe reports what the planner did with them.
```

The advisor is intentionally small: a local single-query candidate
generator.  For one query it derives simple btree candidates (single
column, composite, expression, covering, ASC ordered) from the restrictions
and ordering the planner sees, injects them as hypothetical indexes, and
reports for each whether an index path was built, what `add_path()` did
with it, and whether the final plan uses it.  It is a planner-observable
hypothetical experiment, not an index recommendation.

`in_plan = true` means that a generated candidate was used by this query's
plan in this planning context (statistics, settings, the other candidates
present).  It does not mean the index is useful for the workload.

A shape the advisor does not generate is not a failure of PostgreSQL and
not proof that no useful index exists; this advisor pass did not try it.
Not generated: `ORDER BY ... DESC` / `NULLS FIRST` ordering,
`LIKE 'prefix%'` indexes, partial indexes, same-column OR extraction (an OR
is skipped as a whole).  Skipped clauses are not reported, and atoms beyond
the sixth per relation are dropped by extraction order, not usefulness, and
only counted.  Rules and output: [advisor](docs/user/advisor.md); what was
checked and fixed: [advisor audit](docs/technical/advisor-audit.md).

## Current status

V1 (SQL and JSON 1.1) and experimental V2 build from the same source
on **PostgreSQL 18, 19 and master (20devel)**. The SQL extension needs a patched
server and a matching PGXS build. The [external V2 observer](tools/boundary/wire/README.md)
runs on unpatched Linux builds with suitable symbols and headers. The [compatibility table](patches/APPLYING.md)
pins the tested revisions. For a clean PostgreSQL checkout, run
`python3 patches/apply.py /path/to/postgres` to check the selected
patches and add `--apply` to install them in the source tree.

## PathProbe V2 · one binary stream, two observers

V2 records ordered snapshots of `pathlist` and `partial_pathlist` at entry
and return. PostgreSQL hooks and [Linux eBPF uprobes](tools/boundary/wire/README.md)
share the [PPBND001 projection](tools/boundary/wire/FORMAT.md). The binary
path writes fixed-size rows during planning. JSON is available on request.
Use V1 when the question is which competitor rejected or displaced a path.

On the catalog query above, the two observers produced exactly the same
19,224 bytes for 15 boundary calls on each of three builds without CF 7283 v3.
Try the [recorded example](skills/pathprobe/examples/binary/) offline.

```sh
d=skills/pathprobe/examples/binary
python3 -B skills/pathprobe/scripts/evidence.py "$d/trace.bin" --layout "$d/layout.h" \
  --raw-json "$d/raw.json" --control "$d/control.json"
```

| Optimized build | Old JSON overhead, µs | Binary hook overhead, µs | eBPF / hook planning time in QEMU |
|---|---:|---:|---:|
| PG18 | 34.109 | 1.825 | 1.74× |
| PG19 | 32.461 | 1.815 | 1.87× |
| master (20devel) | 32.442 | 1.892 | 1.95× |

The first two columns are native paired medians of **added time** per plan.
The last compares **total planning times** in a separate emulated Linux
guest. Hardware eBPF overhead remains unmeasured. See the [experiment,
raw results and scripts](experiments/binary-v2/README.md) for all 18 cases.

### Why patch PostgreSQL if eBPF already works ?

The [stock Linux observer](tools/boundary/wire/README.md) can show that a
candidate entered `add_path()` and failed to stay in the list. Which existing
path stopped it ? In [CF 7283](#same-explain-different-planning-history) the
merge join P6 rejected P8, then the hash join P12 displaced P6. The final plan
contains neither P8 nor P6. Two earlier nested-loop attempts on the parent
revision failed precheck and never reached `add_path()` at all.

The [experimental USDT patches](experiments/usdt/README.md) give an external
observer three named places to see the rejecting competitor, the failed
precheck and the base path list before a possible Gather. This avoids finding
those instructions and registers again for each optimized build. PostgreSQL
makes the decisions as usual. eBPF collects the evidence for a selected backend.

Use **no patch** for stock V2 snapshots. Use **one USDT patch** to run the
[overhead experiment](experiments/usdt/README.md#run-on-linux-x86-64).
The [SQL extension](patches/APPLYING.md) has its own hook patches for recording
decisions and injecting hypothetical paths. These are separate builds.

After [registering the experimental API](docs/technical/boundary-v2.md),
use `pathprobe_boundary_binary(query)` for just the bytes or
`SELECT * FROM pathprobe_boundary_capture(query)` to get the stream and
viewer JSON from one planning call. Existing `pathprobe_boundary_json(query, true)`
clients keep their original schema. This is a bounded diagnostic for lab use.

## Install

To analyze existing traces, use the [offline skill](docs/user/pathprobe-skill.md).
To build the extension, follow the
[patch sequence](docs/technical/boundary-v2.md#tested-baseline-and-build)
on a dedicated lab server. This checkout builds the V2 observer into
the same library. After installing it, register the V1 functions in
the test database.

```sql
CREATE EXTENSION pathprobe;
```

For V2 captures, also register the experimental functions in the same
schema using [tools/boundary/install.sql](tools/boundary/install.sql)
as described in the build guide. This requires a superuser.

A loaded extension adds planner hook dispatch even when no probe is active.
Use it for targeted diagnostics, tests and preflight checks.
See [overhead](docs/technical/overhead.md).

## Core hooks patch and coverage

The [current patch set](patches/APPLYING.md) covers path competition,
join prechecks, index decisions, boundary snapshots and post-dispatch
observation. PG18 reports skipped merge and hash families directly at
the planner branches. PG19+ reads the per-pair strategy mask after
previous setup hooks run. Event order can therefore differ across versions.

Read the V1 `coverage` object before interpreting missing events.
It records the decision points instrumented in this run. Check for
truncation as well. If the relevant observation was disabled or the
trace ended too early, the path's fate can remain `unknown`.

```text
add_path_accepted, add_path_displaced  core patch and pathprobe.log_accepted
                                       (the propose functions turn it on)
add_path_rejected                      core patch and pathprobe.min_gap = 0
add_path_removed                       core patch with the removal hook
add_path_precheck                      core patch
index_build                            core patch with the index path hook;
                                       propose functions, hypothetical indexes
survived_snapshot                      available on all three branches
join_excluded                          pathprobe.enable_probe2
post_pathlist_dispatch                 included in the current patch set
```

### Paths supplied by other extensions

A `CustomScan` can come from another extension. Look for `custom_name`
to identify the provider and follow `child_path_ids` to its inputs.
PathProbe uses its own proposal methods and label to identify its
injected candidates.

Check `snapshot_phase` on the survival event. With the current
[post-dispatch hooks](patches/APPLYING.md),
ordinary snapshots follow the base or join pathlist callbacks. Without
them, a callback that runs later can still change the list. A join snapshot
covers one pair of inputs. PostgreSQL retains control of join search,
including the choice of GEQO. See [reading output](docs/user/reading-output.md#sources).

## Basic usage

```sql
SELECT pathprobe('SELECT * FROM t WHERE id = 42');          -- text, for people
SELECT pathprobe_json('SELECT * FROM t WHERE id = 42')::jsonb;  -- for tools

SET pathprobe.explain = on;
EXPLAIN SELECT * FROM t WHERE id = 42;   -- adds a PathProbe section
```

Tools should read the JSON (`events`, `summary`, `coverage`, `limits`), not
the text table.  See [quickstart](docs/user/quickstart.md) and
[reading output](docs/user/reading-output.md).

## Proposed paths

A proposed path is a diagnostic `CustomPath` with given costs and
properties, injected into real `add_path()` competition at a named
relation.  Each candidate gets a fate:

```text
target_not_found  not_examined  unknown  rejected  unknown_after_accept
survived_at_point  survived  displaced  removed  survived_upper  (inconsistent)
```

`target_not_found` is a spec error (no such relation in the query);
`not_examined` means the relation is in the query but planning never reached
the injection point; `unknown` means the outcome was not observed.
`inconsistent` appears only if events contradict a covered decision point,
and is never a normal result.  With `winner_forbidden` the candidate competes
but cannot become the executable plan; a proposed path that reaches the
executor raises an error.  See [proposed paths](docs/user/proposed-paths.md).

## Hypothetical indexes and not_generated

`hypo_indexes` (columns) and `hypo_sql` (`CREATE INDEX` text, superuser) add
hypothetical indexes to the planner; `{"advise": true}` lets the advisor
derive them from the query (see
[current advisor scope](#current-advisor-scope)).  `injected=true` only says
the index was offered.

A hypothetical index may be injected and examined, but still generate no
IndexPath.  pathprobe reports that as `not_generated`, with the reason in
`index_build.not_generated` (`no_useful_input`, `no_leading_clause`,
`scantype_unsupported`), when index-build coverage is available.  The full
hypothetical index fate:

```text
target_not_found  not_examined  not_generated  rejected  displaced
survived  survived_at_point  unknown  (inconsistent)
```

with `fate_reason` for `not_examined` (`rel_not_planned`,
`predicate_not_implied`) and `unknown` (`index_build_not_covered`,
`predicate_not_implied`, `outcome_not_observed`).  `in_plan` says separately
whether the final plan uses the index.  Without `coverage.index_build` a
hypothetical index with no events is `unknown`, never `not_generated`.  Only
pathprobe's hypothetical indexes are recorded at `build_index_paths()`; real
indexes are not.  See [advisor and hypothetical indexes](docs/user/advisor.md).

## Examples

[docs/examples/README.md](docs/examples/README.md) has nine runnable stories,
each a psql script under `examples/` with structural checks
(`examples/run_all.sh` runs them all; superuser and the core patch needed):

```text
1  EXPLAIN is not enough
2  displaced paths
3  target_not_found vs not_examined vs unknown
4  not_generated index paths
5  hypothetical index lifecycle
6  agent preflight evidence
7  advisor candidate lifecycle
8  advisor limitations
9  advisor audit over common query patterns
```

## Testing

The skill and V2 viewer each have an offline test suite.

```sh
python3 -B skills/pathprobe/tests/test_pathprobe.py
python3 -B tools/boundary/test_render.py
```

For a prepared lab server, the extension tests and examples cover the
following areas.

```text
make installcheck             pg_regress slices: observation, propose,
                              agent output, combinatorial invariants
                              (hand-written and generated), security,
                              lifecycle, GEQO dispatch and V2 boundaries
t/010, t/011 (prove)          native Perl TAP model tests over
                              PostgreSQL::Test::Cluster: security boundary
                              and lifecycle correctness; smoke, pairwise,
                              targeted and seeded fuzz modes
tools/gen_pathprobe_tests.py  generator of the combinatorial SQL slice
examples/run_all.sh           the example scripts
```

Tests assert structure and invariants (fate alphabets, coverage-conditioned
counts), never exact costs.  See [model-based tests](docs/testing/model-based-tests.md).

## Security model

Observation (`pathprobe`, `pathprobe_json`) has no extra restriction.  The
propose functions, and with them the advisor and hypothetical indexes, are
full-featured for superusers and run in a restricted, ACL-aware mode for
everyone else: a single `SELECT`; every query level authorized under the
caller's own privileges; relations with row-level security and views or
rules that would expose a base relation under another role refused (fail
closed); `hypo_sql` denied; structured hypothetical indexes btree-only on
relations and columns the caller may read.  Planner output reveals names,
estimates and selectivity, which is why the mode is conservative.  See
[safety and limits](docs/technical/safety-and-limits.md).

## Agent preflight boundary

pathprobe provides structured planner evidence for preflight decisions: for
example coverage gaps, truncation, relations where only a sequential scan
survived, excluded strategies, and the fate of a candidate index.  The policy
decision is outside pathprobe.  See [agent preflight](docs/user/agent-gate.md)
and [example 6](docs/examples/06-agent-preflight.md).

## Documentation map

```text
docs/user/quickstart.md           first commands
docs/user/pathprobe-skill.md      replay, agent prompts and live capture
skills/pathprobe/SKILL.md         portable agent instructions
docs/technical/boundary-v2.md     V2 snapshots, build and verified viewer
docs/user/reading-output.md       event words, sources, summary
docs/user/proposed-paths.md       candidate injection and fate
docs/user/advisor.md              advisor and hypothetical indexes
docs/user/agent-gate.md           evidence for preflight policies
docs/user/comparison.md           EXPLAIN, HypoPG, pg_plan_advice and others
docs/examples/                    the nine runnable stories
docs/technical/event-model.md     event kinds, fate alphabets, invariants
docs/technical/json-format.md     machine-readable output, coverage
docs/technical/architecture.md    layers
docs/technical/implementation.md  code map
docs/technical/output-format-audit.md  readability audit of the output
docs/technical/advisor-audit.md   advisor audit: what it generates and skips, fixes
docs/technical/safety-and-limits.md, overhead.md
docs/testing/                     model-based tests, generator, test matrix
```

## Limitations

- Older V1 traces can have reduced coverage. A build without core hooks
  observes only survivor snapshots and join exclusions. A missing index
  path hook leaves `not_generated` unobservable.
- Hypothetical index paths that end up only inside a BitmapAnd/BitmapOr
  carry no label; their outcome is `unknown(outcome_not_observed)`.
- When `apply_scanjoin_target_to_paths()` rebuilds a pathlist, the paths it
  drops produce no DISPLACED event.
- `path_id` may conflate join paths under GEQO, and any paths without the
  core patch.
- The advisor tries only a fixed family of simple btree candidates for one
  query; see [current advisor scope](#current-advisor-scope).
- `excluded` reports that a join family was blocked, not who blocked it
  (`enable_*`, pg_plan_advice or another extension).
- Not supported for non-superusers yet: probing relations with row-level
  security under the caller's policies, `hypo_sql` for table owners, probing
  through views without exposing base relations, expression or partial
  hypothetical indexes.

## License

PostgreSQL License; see [LICENSE](LICENSE).
