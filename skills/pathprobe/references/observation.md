# Evidence rules

## Read V1 results

Treat JSON `version: "1.1"` as a wire format. Inspect coverage, limits and events in every file, including the proposal. The extension version alone does not establish hook availability. A positive event remains useful in an incomplete run. Name the blind spot before discussing any absence. Absence of a record never establishes why a path is missing.

| Point | Meaning of one positive observation | Coverage flag |
|---|---|---|
| excluded | A join family was excluded for one pair before generation | join_excluded |
| skipped | A join precheck skipped construction. There is no Path ID | add_path_precheck |
| rejected | A constructed Path lost in add_path. Follow dominator_path_id | add_path_rejected |
| accepted | Entry to this relation's list at this event | add_path_accepted |
| displaced | An accepted newcomer pushed an older path out. Follow displacer_path_id | add_path_displaced |
| removed | A newcomer removed an older path and then itself lost. Follow remover_path_id | add_path_removed |
| survived | Present at the named snapshot. Later displacement is possible | survived_snapshot |

Keep `seq` (ordering), `path_id` (local graph key), `rel` (printed planner context) and `label` (proposal) separate. Multiple snapshots may describe one path. For skipped and excluded events the path does not yet exist. A disabled nested loop may still be constructed. Distinguish a reported `skip_reason` from an inferred one. Never join evidence on event adjacency or cost. A missing competitor sequence can mean unlogged acceptance. A path can move into an upper relation, with a different event context. Subquery numbering is local. In GEQO and builds missing core hooks, allocation reuse can conflate V1 IDs. Flag this risk when applicable.

Start from all named real index nodes, including bitmap cases. Follow `outer_path_id`, `inner_path_id`, `subpath_id`, and `child_path_ids` to parents, preserving direction and wrappers such as Memoize. Keep parameterized paths apart using `required_outer`. An IndexScan can also be the bitmap input to a different path. Some inputs are omitted, including CustomPath child lists. A dead end in this graph can mean missing instrumentation. V1 decision hooks do not cover add_partial_path.

Describe `decided_by` as PathProbe's recomputation. Core does not supply that reason. It can involve disabled nodes, fuzzy costs, pathkeys, required outer relations, parallel safety, rows, exact cost or tie. With `unknown`, leave the deciding test open. A reported `gap_cost` is not generally the distance to the dominator. Costs are planner estimates. No latency or throughput inference follows.

For a real index, inspect a paired EXPLAIN (FORMAT JSON) to report its presence by name. That plan belongs to a separate planning call. EXPLAIN and the V1 path graph have no shared physical Path ID. Qualify names with the relation, alias and schema where available. If ambiguous, say so. If only EXPLAIN is available, identify alternatives as hypotheses and specify the missing observations.

## Interpret proposals

Prefer `candidates[]` and `hypo_indexes[]` over legacy fields. Map a hypothetical index by name and `hypo:<name>` label. A synthetic OID can collide with a real one. If an OR arm has no label, inspect the anonymous IndexScan children of BitmapOr and the BitmapHeapScan parent. A rejected parent does not establish a direct rejection of its child. Repeat the query without the hypothetical index before suggesting further instrumentation. Do not assume the API can add missing labels. Report the injection, covered build calls, number generated, fate and `in_plan` separately. Preserve the reported fate reason. Build coverage concerns hypothetical indexes only.

- `target_not_found` means the target did not match. `not_examined` means an identified target did not reach the relevant point. `not_generated` needs a covered build call producing no path. Do not assign these fates from a silent real-index trace.
- One index can produce several paths. A displacement of one path does not settle the aggregate fate. Upper-rel events may contribute to counts. A true `in_plan` concerns only this hypothetical run.
- Treat `unknown`, `unknown_after_accept`, `survived_at_point`, `inconsistent`, any truncation or contradictory evidence as unresolved for a final claim. Inspect `advisor.truncated` and `advisor.atom_truncated` independently. An omitted shape may be outside the advisor's small btree family.
- Check candidate sets jointly and individually before attributing benefit. A lower plan cost for one query cannot establish workload benefit. No recommendation to create an index follows without separate workload, write, space and measured execution evidence.

## Read V2 boundaries

For PPBND001 require `trace.bin` and the matching `layout.h`. Treat the
layout as data. Verify the header, layout fingerprint, lengths, nesting,
completion order and both ordered diffs. The fingerprint covers the layout
only. Keep the capture manifest. Never infer build identity from the
fingerprint or reconstruct a missing plan. If raw JSON accompanies a
stream, require equal server versions and equal projected event arrays.

For JSON require raw `pathprobe.boundary.raw/0.1` or exported `pathprobe.boundary/0.1` with projection Boundary-001. Replay ordered edits on both `regular` and `partial` arrays. Include duplicate values and reorderings. Report operation, entry ID, completion index, context, before/after sizes and changed projections. Candidate input is separate for add_path and add_partial_path. IDs label operation entry and records complete in a possibly different order.

Equality means only equality in this projection. A candidate and unchanged output do not prove rejection. A replacement span does not prove mutation. Never infer object identity, causal provenance, continuous history or correspondence to a V1 event. Full clauses, subpaths and many expression details are missing. The same relids can occur in multiple contexts. Tag names depend on the exact core revision. No events may mean a disabled capture or no observed boundary.

With control, check an empty event list and exact serialized plan equality. A mismatch blocks neutrality claims. Even equality only holds for these serializations. SQL, build revision and control provenance need independent recording. Replaying a normalized export checks the edits, not the authenticity of its originating bytes.

## Primary references

The [binary fixture](../examples/binary/README.md) records its own baseline. For the earlier JSON fixtures use the [tested PathProbe tree](https://github.com/obartunov/pathprobe/tree/e5a3b42bec14d865d3a79ea795772989c0d18692), especially `docs/technical/json-format.md`, `event-model.md`, `safety-and-limits.md` and `boundary-v2.md`. The V2 renderer, tag map, diff, replay and viewer in this package come from its `tools/boundary/`. The lab fixture adapts examples 01 and 05. Both viewers include a fallback for older browsers. See LICENSE.

The CF 7283 catalog cases use [separate pinned 20devel revisions](../examples/cf7283/README.md). The earlier bundled join and index cases are actual observations on the tested tree with PostgreSQL 20devel f03a0f8. The base, merge-off and hash-off directories use the same join fixture. The reduced run omits acceptance logging, the truncated run caps events at 16, and the advisor run uses the automatic candidate generator. The bitmap-or case proposes one btree on (a,b) for the OR query recorded in that file. The removed example comes from the controlled regression case in sql/pathprobe_graph.sql section 8. The separate parallel pair comes from Boundary-004, results/parallel-{raw,control}.json. Treat its SQL and settings as unknown from these two files alone. Run `python3 -B tests/test_pathprobe.py` for local checks.
