# Same EXPLAIN, different planning history

[CF 7283 v3](https://commitfest.postgresql.org/patch/7283/), by Andrey
Kazarinov and Alexander Melnikov, allows PostgreSQL to pull up a subquery
past an inlineable CTE. This [catalog query](query.sql) asks for the OIDs
of relations and their row types. In the parent trace a SubqueryScan
appears at #6. In v3 the planner can consider a lookup on `pg_type.oid`
parameterized by the current row of `pg_class`.

## Replay from the skill root

```sh
python3 -B scripts/cf7283.py --html cf7283.html
python3 -B scripts/evidence.py examples/cf7283/v3/v1.json --path-id 8
python3 -B scripts/evidence.py examples/cf7283/v3/v1.json --path-id 6
```

The first command verifies the saved runs. Omit `--html` for text only.
The reader compares the short plans as bytes and each parsed JSON plan
with a separately recorded control on the same revision without diagnostic
hooks. These four runs reproduce a known example. The prediction files
record expectations from that example, not blind predictions.

| Capture | Separate EXPLAIN | What to inspect |
| --- | --- | --- |
| [Parent](base/plan.json) | Hash Left Join, 54.49, Inner Unique false | [#2](base/v1.json) rejects the plain index-only scan. #11 and #12 are precheck skips. |
| [v3](v3/plan.json) | Hash Left Join, 49.79, Inner Unique true | [#4 and #5](v3/v1.json) accept two index paths. Inspect P8 and its competitors. |
| [v3, hash off](hash-off/plan.json) | Merge Right Join, 67.60 | [#14](hash-off/v1.json) still rejects the memoized loop. The chosen merge join uses an unparameterized index-only scan. |
| [v3, selective](selective/plan.json) | Nested Loop Left Join, 12.60 | [#16](selective/v1.json) accepts P10 with an index-only inner scan, without Memoize. This query adds `WHERE s.relname = 'pg_class'`. |

The [parent](base/brief.txt) and [v3](v3/brief.txt) text outputs match.
That equality applies only to `EXPLAIN (COSTS OFF)` in these recordings.

### Read four links in the v3 trace

| Source | Field | Target |
| --- | --- | --- |
| P8 Nested Loop | `inner_path_id` | P9 Memoize |
| P9 Memoize | `subpath_id` | P4 Index Only Scan, `required_outer = {1}` |
| #13, P8 rejected | `dominator_path_id` | P6 Merge Join, accepted at #10 |
| #16, P6 displaced | `displacer_path_id` | P12 Hash Join, accepted at #15 |

The first two links describe composition. The next two describe competition.
P8 (103.26) lost to P6 (98.60) before P12 (49.79) was accepted. The
competitor IDs are recorded directly. `decided_by` is reconstructed.
EXPLAIN was collected separately and carries no PathProbe IDs. Costs are
estimates. No execution times were measured.

## Reproduce on dedicated lab servers

The source revisions are the two parents of the
[CFBot test merge](https://github.com/postgres/postgres-cfbot/commit/953e5e84aa60dccdafafd7c194204402e774418a).
Use the pinned revisions because the CFBot branch moves.

```sh
git clone --no-checkout --depth=1 --branch cf/7283 https://github.com/postgres/postgres-cfbot.git pg-cf
git -C pg-cf fetch --depth=2 origin e5a37b50aef1ca40d7fa1f8de180887cabb46945
git -C pg-cf worktree add --detach ../pg-base 5c6276d533ed519c615c5d60692c95888f171340
git -C pg-cf worktree add --detach ../pg-v3 e5a37b50aef1ca40d7fa1f8de180887cabb46945
```

Build each tree first without hooks and then with the same PathProbe
[compatibility changes](https://github.com/obartunov/pathprobe/commit/e4270d807a8eebd834d06ded1bb6d943cfe445a5).
Follow `patches/APPLYING.md` in the PathProbe repository. Use separate
prefixes, clean extension builds, no preload and a fresh cluster per
revision. The lab used `--enable-cassert --enable-depend --without-icu
--without-readline CFLAGS=-O0`, UTF8, C locale, `jit=off` and
`autovacuum=off` for the short experiment. No fixture tables were added.
Start the control server first. From this example directory run the
following for each matching case on the clean server. Set `PGHOST`,
`PGPORT`, `PGUSER` and `PGDATABASE` to the reviewed lab values.

```sh
case_name=base   # base on the parent, then v3, hash-off and selective on v3
out=$(mktemp -d)
sql=$(cat "$case_name/query.sql")
setup=''
if [ "$case_name" = hash-off ]; then setup='SET enable_hashjoin=off;'; fi
psql -XwqAt -v ON_ERROR_STOP=1 -c "$setup EXPLAIN (FORMAT JSON, SETTINGS TRUE) $sql" > "$out/control-plan.json"
```

Stop the clean server and start the **same revision** with hooks on its
own test cluster. Install V1 with `CREATE EXTENSION pathprobe` once.
Use the same lab connection. In the example directory, run the following
in Bash for the matching case, retaining its output directory.

```bash
rev=5c6276d533ed519c615c5d60692c95888f171340
if [ "$case_name" != base ]; then rev=e5a37b50aef1ca40d7fa1f8de180887cabb46945; fi
vary=()
if [ "$case_name" = hash-off ]; then vary=(--vary enable_hashjoin=off); fi
psql -XwqAt -v ON_ERROR_STOP=1 -c "$setup EXPLAIN (COSTS OFF) $sql" > "$out/brief.txt"
python3 -B ../../scripts/capture.py --reviewed-lab --full --revision "$rev" \
  --lab-host "$PGHOST" --port "$PGPORT" --database "$PGDATABASE" --user "$PGUSER" \
  --sql-file "$case_name/query.sql" --out "$out/run" "${vary[@]}" \
  --prediction 'Check whether the saved index and join outcomes recur.'
python3 -B ../../scripts/study.py "$out/run" --index pg_type_oid_index
python3 -c 'import json,sys; assert json.load(open(sys.argv[1])) == json.load(open(sys.argv[2]))' \
  "$out/control-plan.json" "$out/run/plan.json"
```

Keep each new run separate. Catalog contents, statistics and planner
versions can change the plan and the event sequence. The offline replay
checks this pinned example only. PG18 and PG19 support for PathProbe does
not imply that those servers include the CF patch.
