# PathProbe skill for PostgreSQL planner investigations

Did an optimizer patch change the search if `EXPLAIN (COSTS OFF)` still
prints the same Hash Left Join? The [PathProbe skill](../../skills/pathprobe/SKILL.md)
follows path links and competitor events in recorded traces. The catalog
example uses PostgreSQL 20devel before and after CF 7283 v3. The older
orders and customers examples use synthetic data from 20devel `f03a0f8`
and PathProbe `e5a3b42`. All replays work offline with Python 3.9+.

## Get the files

The `main` branch contains the extension, the portable skill and the
recorded examples. For a fresh checkout, run the following commands.

```sh
git clone --branch main https://github.com/obartunov/pathprobe.git
cd pathprobe
```

In an existing clone, use `git fetch origin` and `git switch main`
with a clean working tree. All the examples below use repository paths.

## Start with the optimizer patch

```sh
python3 -B skills/pathprobe/scripts/cf7283.py --html cf7283.html
```

The script verifies the manifests and the no-hook controls, then checks
both short plans and the V1 links behind the example. The report opens on
v3. Click #13 and #16 to see `dominator_path_id` and `displacer_path_id`.
Switch to the parent to see the rejected index path. The other tabs isolate
the hash join setting and a query change. The viewer is in Russian and
the console summary is in English. Use a new filename on each run.

Try this prompt with the [recorded inputs](../../skills/pathprobe/examples/cf7283/README.md).

> Replay CF 7283 v3 without a server. Which path rejected the memoized
> nested loop? What happened to that competitor? Show how you know,
> then explain what changed in each follow-up.

## Try the three recorded runs

From the repository root, use Python 3.9 or later. The offline tools use
the standard library. They need no server, agent account or API key.
The following shell commands keep the output in a fresh directory.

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

Open the printed file locally. Choose a run, select a path and expand
an event to see the fields behind the conclusion. The study viewer uses
Russian labels. The JSON report uses English field names. The viewer
needs JavaScript and makes no network requests.

All three runs planned [the same SELECT](../../skills/pathprobe/examples/join.sql).

```sql
SELECT *
FROM ex1_orders o JOIN ex1_customers c ON c.id = o.customer_id
WHERE c.region = 3;
```

| Run | Separate EXPLAIN | What V1 recorded |
| --- | --- | --- |
| [Base](../../skills/pathprobe/examples/base/v1.json) | Hash Join, two sequential scans | MergeJoin P17 used IndexScan P2. It entered the list at event 25. HashJoin P19 displaced it at event 29. |
| [Merge off](../../skills/pathprobe/examples/merge-off/v1.json) | Same plan tree and estimates | Events 15 and 29 record exclusion of merge join for two input pairings. |
| [Hash off](../../skills/pathprobe/examples/hash-off/v1.json) | Nested Loop with an index scan on orders | MergeJoin P17 survived at event 29. NestLoop P19 displaced it at event 34 and used parameterized IndexScan P3 as its inner input. |

The first two EXPLAIN results have identical `Plan` objects. Their
`Settings` differ. Only the event stream shows that a merge join using
the index competed in the first run. In the third run,
[the prediction](../../skills/pathprobe/examples/hash-off/prediction.json)
anticipated a possible merge join. The final plan used a nested loop.
Disabling a strategy here tests an explanation. It gives no evidence about
elapsed time or the best setting for a workload.

### Follow one path

```sh
python3 -B skills/pathprobe/scripts/evidence.py \
  skills/pathprobe/examples/base/v1.json \
  --plan skills/pathprobe/examples/base/plan.json \
  --index ex1_orders_customer_idx
```

Read `evidence_limits` first. Then look at `matches_and_parents`.
Here P2 and P3 are different scans on the same index. P3 needs an
outer row from `{2}`. P4 uses P3 as a bitmap input and loses at event 4.
That rejection concerns P4. P3 appears in a later snapshot at event 5.

Use `--path-id 17` instead of `--index` for a single node. Inspect
`outer_path_id`, `inner_path_id` and `subpath_id` to find inputs.
The `displacer_path_id` on event 29 identifies the accepted competitor.
`decided_by` gives PathProbe's reconstruction of the comparison.

Path IDs and event numbers belong to a single trace. P19 happens to be
a HashJoin in one run and a NestLoop in another. EXPLAIN comes from a
separate planning call and has no shared Path IDs. For two loose V1
files use `--compare second.json` and optionally `--other-plan plan2.json`.
Compare reported coverage, SQL, relation context and settings before
interpreting the counts. See [the JSON contract](../technical/json-format.md).

## Use the skill with an agent

Give an agent access to the complete [skills/pathprobe](../../skills/pathprobe/)
directory. An agent that supports local skills can load that directory
using its usual installation procedure. Keep `SKILL.md`, the references,
scripts, fixtures and viewer together. A client with repository access
can also read the instructions directly. If the skill is installed and
the client supports named invocations, start the request with `$pathprobe`.
For a client working from the checkout, try this prompt.

> Use skills/pathprobe/SKILL.md offline. Compare base, merge-off and
> hash-off for ex1_orders_customer_idx. Which join used the index and
> what happened to it? Cite event numbers. Check the original prediction
> and tell me what remains unknown.

The agent uses three scripts. You can run any of them yourself.

| Script | Input | Result |
| --- | --- | --- |
| [evidence.py](../../skills/pathprobe/scripts/evidence.py) | A trace or a verified V2 export | A JSON explanation of one observation, with coverage or verification limits |
| [study.py](../../skills/pathprobe/scripts/study.py) | One or more capture directories | Manifest checks, predictions, evidence and an optional interactive HTML report |
| [capture.py](../../skills/pathprobe/scripts/capture.py) | A prediction, a reviewed SELECT and a disposable local lab | A new capture directory with separate planning results and a manifest |

For your own case, supply V1 JSON and a matching EXPLAIN in JSON format,
or a capture directory from the collector. Ask for the shortest chain of
observations that supports an answer and one test that could falsify it.
If only EXPLAIN is available, the agent can identify a missing alternative
and propose a measurement. It cannot reconstruct an unrecorded search.

## Read binary V2 events

The skill accepts PPBND001 from either producer. From the repository root,

```sh
d=skills/pathprobe/examples/binary
python3 -B skills/pathprobe/scripts/evidence.py "$d/trace.bin" --layout "$d/layout.h"
python3 -B skills/pathprobe/scripts/evidence.py "$d/trace.bin" --layout "$d/layout.h" \
  --raw-json "$d/raw.json" --control "$d/control.json"
```

The first command verifies ordered array edits without a plan. The second
also requires exact event agreement and checks the serialized plan against
a disabled control. Use `scripts/wire.py TRACE LAYOUT` from the skill folder
to print just the event array. Read the [fixture notes](../../skills/pathprobe/examples/binary/README.md)
before comparing with the V1 patch investigation.

## Check a V2 boundary

V2 records ordered snapshots of `pathlist` and `partial_pathlist`.
The command below creates a standalone viewer and an export in
a fresh directory.

```sh
out=$(mktemp -d)
python3 -B skills/pathprobe/scripts/evidence.py \
  skills/pathprobe/examples/base/raw.json \
  --control skills/pathprobe/examples/base/control.json \
  --sql-file skills/pathprobe/examples/base/query.sql \
  --revision f03a0f8 --entry 5 \
  --html "$out/boundary.html" --export "$out/boundary.json" \
  > "$out/entry-5.json"
python3 -B skills/pathprobe/scripts/evidence.py "$out/boundary.json"
printf '%s\n' "$out/boundary.html"
```

The base capture has 23 boundaries. The reader replays 46 ordered
comparisons and checks multiplicities, including duplicate values.
At entry 5 a candidate was supplied and both projected lists stayed
unchanged. This alone leaves its fate open. V2 entry 5 has no implied
connection to V1 event 5.

The control has no boundary entries and its serialized plan matches this capture.
Without a control the comparison remains untested. Supply the revision
only for a known matching server build. SQL and revision are supplied
separately. Read [the boundary contract](../technical/boundary-v2.md)
for the limits of the projection.

## Check incomplete and counterfactual evidence

The following inputs are relative to [skills/pathprobe/examples](../../skills/pathprobe/examples/).
Use `scripts/evidence.py` from the skill directory for individual files.

| Input | Check |
| --- | --- |
| `reduced.json` | Acceptance and displacement logging were off. A missing event cannot settle whether a path entered the list. |
| `truncated.json` | The run reached its 16-event cap. Keep positive observations and leave later outcomes open. |
| `removed.json --label cA` | A newcomer removed cA and then itself lost. Follow `remover_seq` to the rejection. |
| `hypothetical/proposal.json` | Both indexes were injected. Only `on_a` reached the final plan. The recorded build call for `on_b` generated zero paths. |
| `bitmap-or.json` | The BitmapHeapScan lost. Unlabeled BitmapOr children leave the proposed index's own fate unknown. |
| `advisor.json` | Check candidate and atom truncation separately. Report any cost change for this query only. |
| `parallel.json --control parallel-control.json --entry 4` | Inspect both arrays at an add_partial_path boundary. Entry order and completion order differ. |

For a complete hypothetical experiment, run
`python3 -B skills/pathprobe/scripts/study.py skills/pathprobe/examples/hypothetical`
from the repository root. Read the baseline EXPLAIN and the separate
`proposal.hypo_indexes` results. The [observation rules](../../skills/pathprobe/references/observation.md)
describe the recorded states and their limits.

## Collect a new experiment in a local lab

Use a disposable server, a trusted schema and a reviewed SELECT. A local
address alone does not establish that the database is disposable.
For PG18, PG19 and master, follow the [build and registration instructions](../technical/boundary-v2.md).
The recorded examples predate the optional post-dispatch patch. For
new captures, check `coverage.post_pathlist_dispatch` and the
[snapshot phase](reading-output.md#sources) before comparing events.
`CREATE EXTENSION pathprobe` registers the V1 SQL functions. V2 also
requires explicit registration in the extension schema and a superuser.

The [lab protocol](../../skills/pathprobe/experiments/protocol.md) includes
a controlled pair. From `skills/pathprobe/`, use the following sequence
with `LAB_HOST` (an absolute socket directory or `127.0.0.1`), `LAB_PORT`,
`LAB_DATABASE` and `LAB_USER` set explicitly. Use a fresh lab database with
the extension and the V2 functions installed. The commands use
noninteractive authentication. If needed, set
`PGPASSFILE` for the lab connection. The fixture creates and populates tables.
Skip the fixture for an existing dataset and supply your own SELECT.

```sh
set -eu
: "${LAB_HOST:?}" "${LAB_PORT:?}" "${LAB_USER:?}" "${LAB_DATABASE:?}"
out=$(mktemp -d)
psql -X -w -v ON_ERROR_STOP=1 -h "$LAB_HOST" -p "$LAB_PORT" \
  -U "$LAB_USER" -d "$LAB_DATABASE" -f experiments/lab.sql
python3 -B scripts/capture.py --reviewed-lab \
  --lab-host "$LAB_HOST" --port "$LAB_PORT" \
  --user "$LAB_USER" --database "$LAB_DATABASE" \
  --sql-file examples/join.sql --full --v2 \
  --prediction 'A merge join using the orders index will be displaced.' \
  --out "$out/base"
python3 -B scripts/study.py "$out/base" --index ex1_orders_customer_idx
```

With `--v2`, `trace.bin` and `raw.json` come from one planning call.
`layout.h` identifies the projection and `control.json` comes from a second
planning call. `study.py` checks the hashes and event agreement. Select
`--v2-json-only` for the older API or wider queries. For V1 alone omit `--v2`. Supply `--revision` with the PostgreSQL
commit when known. New V2 raw JSON contains tag names. Use
`--revision f03a0f8` only for that historical build.
Omit `--full` where the role cannot set restricted logging parameters.
To test a change, add `--vary enable_hashjoin=off`. To test named btrees,
use `--hypo examples/indexes.json` with `--sql-file examples/hypo.sql`.
Use `--advisor` to generate candidates. Supply a new prediction and a
new output directory for each run.

The collector writes the prediction before planning. It requests
separate plans in one read-only, repeatable-read transaction and rolls
back. It never requests EXPLAIN ANALYZE. Planning can invoke functions
and extension callbacks. The simple input filter cannot make untrusted
SQL safe.

Keep captures and generated HTML private. They may include SQL literals,
role names, object names and planner metadata. The manifest checks for
mixed or altered files. It cannot authenticate their origin. Review
`evidence_limits` even after a successful command.

## Verify the package

From the repository root run the offline suite.

```sh
python3 -B skills/pathprobe/tests/test_pathprobe.py
```

The tests cover graph links, incomplete observation, hypothetical
attribution, both ordered arrays, mismatched controls, damaged manifests
and report generation. Use the separate
[extension tests](../../README.md#testing) for changes to PostgreSQL or
the extension.
