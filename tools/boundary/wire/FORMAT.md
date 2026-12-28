# PathProbe Boundary-001 binary format, version 1

The same projection in [projection.h](projection.h) is compiled twice. The PostgreSQL
module reads backend memory using fixed-size memcpy. The eBPF program reads
the same fields using bpf_probe_read_user. Each reserves a zeroed row before
filling it. Pointers stay inside the observer. The header is added once,
outside the planner, and does not encode the producer, PID, timestamps or
other run-specific data. Keep provenance separately.

## Header

All integers are little-endian. The fixed header is 40 bytes. Python struct
format is `<8s6I8s`.

| Offset | Type | Field |
|---:|---|---|
| 0 | char[8] | PPBND001, no terminator |
| 8 | u32 | PG_VERSION_NUM |
| 12 | u32 | bytes per row, 176 |
| 16 | u32 | total rows, excluding header |
| 20 | u32 | completed events |
| 24 | u32 | maximum nesting depth |
| 28 | u32 | reserved, zero |
| 32 | byte[8] | first eight bytes of SHA-256 of generated layout.h |

The layout fingerprint detects accidental use of the wrong offsets file.
It is neither a checksum of the payload nor an identifier of the exact
PostgreSQL commit. Preserve the revision file and layout.h alongside the
stream. This experimental format is pinned to 64-bit little-endian builds.

## Payload

Rows contain 22 unsigned 64-bit words. Word zero is the row type. Other
words hold the raw bits of the source field, zero extended to 64 bits.
Float fields preserve the IEEE binary64 bit pattern. Decode signed
attribute numbers as i16 and other signed integers as i32. Boolean fields
are 0 or 1. Bitmaps are one bitmapword with empty sets encoded as zero.
Unused words must be zero. No floating point arithmetic is performed in BPF.

The following lists give consecutive field names starting at word 1.

* **1 · boundary** — op, entry ID, return flag, relation kind, relids, regular count, partial count.
* **2 · path** — tag, pathtype, parent kind, parent relids, rows, disabled_nodes, startup, total, parallel_aware, parallel_safe, parallel_workers, required_outer, has_param_info, param_rows, key count, target width, target startup, target per_tuple, target expression count, index OID, index scan direction.
* **3 · key** — opfamily, cmptype, nulls_first, EC relids, EC sortref, EC collation, member count.
* **4 · expression** — tag, varno, attno, type, typmod, collation, level, nullingrels. Only the tag is populated for non-Var expressions.

Operations 1–5 are add_path, add_partial_path, set_rel_pathlist,
SS_charge_for_initplans and adjust_paths_for_srfs. A boundary is followed
by one candidate path only on entry for ops 1–2, then by all regular and
all partial paths in list order. A path is followed by all its keys, then
its target expressions. A key is followed immediately by its member
expressions. Preorder framing requires no pointer lookup. Entry IDs start
at one. A stack pairs return records with their entries. The decoder emits
events in completion order.

## Limits and failure handling

A fresh state represents one backend and one planning call. Maximum depth
32, maximum 16 elements in each list, maximum 16,384 rows. CustomPath,
a multiword bitmap, an unsupported callback or an incomplete stream are
outside the contract. The native writer rejects unknown operations. The
five BPF probe pairs cannot see third-party callbacks that have no probe.
A missing instrumented call may escape structural checks, so reference
comparison remains essential.

Error codes in the writers are 1 for a failed field read, 2 for capacity,
3 for bitmap width, 4 for list length, 5 for invalid parent or target or
CustomPath, 6 for relation tag, 7 for operation, 8–10 for stack mismatch
or overflow, and 11 for an empty or incomplete native trace. Any error
invalidates the entire capture. Only export after state validation.
