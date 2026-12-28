# Boundary observer (PathProbe V2, experimental)

To inspect a real capture without building PostgreSQL, run the
[offline boundary example](../user/pathprobe-skill.md#check-a-v2-boundary).
It includes a control and verifies both ordered arrays. The same
[skill](../../skills/pathprobe/SKILL.md) can read V1 event logs separately.

## Architecture

A planner operation is a black box. Capture the ordered arrays of projected
Path values at its entry and exit: `pathlist` (`regular`) and
`partial_pathlist` (`partial`). Include relation context and, for
`add_path` / `add_partial_path`, the proposed candidate as a separate input.
The candidate must be recorded even when the collection does not change.

```text
input state + candidate (if any)   planner operation   output state
             \                                         /
                       checked ordered value diff
```

Compare values without copying planner decision algorithms. Snapshots own
their serialized values. Equality is equality in the observed projection;
it is not physical Path identity. A replace span is an edit to the array,
not proof of an in-place mutation. Relation kind and relids describe the
context, not a unique relation identity. V1 decision events are a separate
layer; never infer causes, acceptance, object lifetime or unobserved
intermediate history from a boundary diff. No global PathID or membership
registry is needed by V2. Add instrumentation only after a concrete question
cannot be answered at existing boundaries.

## Binary capture and JSON compatibility

The default writer is [PPBND001](../../tools/boundary/wire/FORMAT.md).
[PostgreSQL hooks](../../pathprobe_wire.c) and [external eBPF](../../tools/boundary/wire/README.md)
compile the same field projection. Each observer owns its snapshots. Each
native backend has up to 2.75 MiB of static row storage. A strict capture
requires at least one completed call and rejects incomplete streams.

| SQL | Result and use |
|---|---|
| `pathprobe_boundary_binary(text)` | `bytea` containing only a header and rows. No plan serialization or JSON. |
| `pathprobe_boundary_layout()` | Exact ASCII `layout.h` for that module. Preserve the final newline and the server revision. |
| `pathprobe_boundary_capture(text)` | One row with `trace bytea` and `raw_json text`. Calls the planner once and renders the events after planning. |
| `pathprobe_boundary_json(text, boolean DEFAULT true)` | Original raw/0.1 text. Passing `false` plans separately with the observer off and returns empty events. |

```sql
SELECT octet_length(trace), json_array_length(raw_json::json->'events')
FROM pathprobe_boundary_capture('SELECT oid FROM pg_catalog.pg_class');
```

Use the function in FROM so that referencing both output columns invokes
it once. Calling the binary and JSON functions separately plans twice.
The stream omits the serialized plan and full tag dictionary. The offline
[decoder](../../skills/pathprobe/scripts/wire.py) can recover event JSON
from bytes and layout alone. A full viewer document needs plan metadata.

The shared projection supports five operations, lists up to 16 elements,
one bitmap word per set, nesting up to 32 and up to 16,384 rows. A
`CustomPath` or an extra callback cannot be represented. Both functions
returning bytes fail on unsupported input. For JSON-only callers, the
observer renders the valid prefix and continues using the older serializer
on wider inputs within its limits, without replaying the query. In that case
JSON work can still occur during planning. V1 and its SQL version stay unchanged.

## Tested baseline and build

Start from a clean PostgreSQL 18, 19 or master checkout. Check the
[tested commits and adapter selection](../../patches/APPLYING.md).
Use a separate prefix and build directory for each server version.
Use a native 64-bit little-endian build with Python 3 and a C compiler.
PGXS generates the layout by compiling and running a small program against
the selected server headers. Rebuild when changing installs. Use fresh
sessions after replacing the shared library. Run from the PathProbe root.

```sh
set -eu
src=/path/to/postgres
prefix=/path/to/install
python3 patches/apply.py "$src" --apply
(cd "$src" && ./configure --prefix="$prefix" --enable-cassert && make -j4 && make install)
export PATH="$prefix/bin:$PATH"
make PG_CONFIG="$prefix/bin/pg_config" clean
make PG_CONFIG="$prefix/bin/pg_config" -j4
make PG_CONFIG="$prefix/bin/pg_config" install
```

The ownership port preserves the upstream `9b5d4e3331753b3399e84965093109cac8f364bf`
checks, including V1 deferred free. The boundary patch wraps six observation
points, without replacing the planner's competition or join-search logic.
PathProbe leaves `join_search_hook` untouched so PostgreSQL still
selects GEQO or standard search. The current patch set runs its
base observer outside the `set_rel_pathlist_callback` boundary and
before gather generation. The callback boundary appears only if an
ordinary hook runs. Its absence can change entry counts between builds.
The V1 `snapshot_phase` field describes V1 snapshots only. The V2
wire format and the scope of each V2 comparison stay the same.

On a **dedicated test server**, start PostgreSQL using that installation,
with `pathprobe` not in preload libraries for the GEQO regression. Run as a
superuser of the disposable test server:

```sh
make PG_CONFIG="$prefix/bin/pg_config" installcheck
python3 tools/boundary/test_render.py -v
psql -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION IF NOT EXISTS pathprobe'
psql -X -v ON_ERROR_STOP=1 --single-transaction -f tools/boundary/install.sql
```

Run the registration script in the trusted extension schema, including on
upgrades from the JSON-only registration. These functions are separate from
the released 1.1 extension. They check superuser access. Planning one
reviewed SELECT can still invoke functions and extension callbacks. To
remove the optional API in that schema, run

```sql
DROP FUNCTION pathprobe_boundary_capture(text), pathprobe_boundary_binary(text),
  pathprobe_boundary_layout(), pathprobe_boundary_json(text, boolean);
```

## Collect and view a new query

Keep the query text and raw observation from the same workload and settings.
For example, save the SELECT text in `query.sql` and run:

```sh
psql -X -qAt -v ON_ERROR_STOP=1 -v query="$(cat query.sql)" <<'SQL' > raw.json
SELECT pathprobe_boundary_json(:'query', true);
SQL
python3 tools/boundary/render.py raw.json --sql-file query.sql \
  --output viewer.html --json-output boundary.json
```

Open the HTML locally. It contains the captured observations and checked
ordered diffs, with no database or network connection. For a controlled
comparison, collect a second raw JSON with `capture=false`, under the same
settings and query, and pass `--control control.json`; the renderer checks
exact equality of serialized planned statements. That does not prove
semantic equivalence under all conditions. New raw captures include `pg_version_num`,
`node_tags` for the observed tags and `rel_kinds` from the build. The
renderer uses these names even when a caller supplies a revision. It
rejects differing version numbers between capture and control. Only
legacy captures without dictionaries need `--revision f03a0f8` for the
archived mapping. Other unmapped tags stay numeric.
The SQL and revision are supplied by the caller; the raw capture does not
authenticate them. The viewer does not fabricate settings or control results.
Trace files may contain sensitive schema, expressions, plans or other SQL
metadata: review before sharing.

## JSON contract

Raw API (`pathprobe.boundary.raw/0.1`): `projection` (currently Boundary-001),
`plan` (full nodeToString planned statement list), and `events` in completion
order. Each event has entry `id`, operation, independent `before` and `after`
snapshots (`context`, `regular`, `partial`), and a candidate only at the two
candidate-add boundaries. IDs reset per capture. Nested calls may complete
out of entry order; neither order is a full mutation timeline.

Projected fields include NodeTag, plan node type, parent context, rows,
startup/total cost, disabled_nodes, parallel fields, required_outer and
parameter rows, ordered pathkeys and projected equivalence-class members,
projected target, index OID/direction and CustomName/flags in JSON fallback.
Non-Var expressions are tag-only; full index clauses, child paths and many
subtype fields are not captured. Do not infer equivalence of semantic paths
from equal projected values.

Export (`pathprobe.boundary/0.1`): original events plus completion index,
ordered diff for both arrays, input hash and explicit caller metadata. Edit
scripts contain equal/delete/insert/replace spans with half-open, zero-based
input/output ranges; insert/replace carry output values. Multiset equality,
addition and removal counts include duplicates and do not imply identity.
Independent replay checks every span against the output and checks counts
separately. Costs are planner units, not latency. A valid empty diff can
coexist with an observed candidate and with unknown intermediate history.

## Research limits

Boundary-003 compared the recorded projection with independent Frida reads
on six boundaries (194/194 transitions); Boundary-004 measured the same
collector in an optimized build. Large cases are expensive: repeated full
snapshots and offline diffs can dominate planning time. The JSON 10,000-event and
64-MiB byte caps are diagnostic caps, **not** a strict backend memory budget;
temporary buffers and final plan serialization can exceed the byte cap.
Cancellation/recovery was tested with a diagnostic callback, not a guarantee
of prompt interrupts inside every serializer. No production release,
exhaustive coverage, arbitrary extension safety, or
independent human review is claimed. Use V2 on targeted queries in the lab.
