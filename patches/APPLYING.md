# PostgreSQL compatibility

This guide installs server hooks for the **SQL extension**. V1 uses them
to record planner decisions and track injected paths. The V2 SQL functions
use them to capture path lists. Use a separate source tree and installation
prefix per build.

For snapshots on an unmodified server, use the [external V2 observer](../tools/boundary/wire/README.md).
To observe rejections, precheck failures and pre-Gather lists with eBPF,
see the separate [USDT experiment](../experiments/usdt/README.md).
Start that experiment from clean PostgreSQL sources without the hooks below.
The offline viewer works without a database.

| PostgreSQL branch | Tested source revision | Join adapter | Index adapter |
| --- | --- | --- | --- |
| REL_18_STABLE (18.7) | `800f63905a17256e1d6587955948a44d18491473` | joins-18 | index-18-19 |
| REL_19_STABLE (19.0) | `1961cbd9cbec1498da92f0bab09a244663fd92e2` | joins-19plus | index-18-19 |
| master (20devel) | `c9bd897066dbd77f62a9c8101e325f561697a686` | joins-19plus | index-20 |

From the PathProbe root, check a clean PostgreSQL checkout, then apply.

```sh
python3 patches/apply.py /path/to/postgres
python3 patches/apply.py /path/to/postgres --apply
```

The helper rehearses the patch set on temporary copies, checks the three
precheck labels against their enclosing functions and runs `git apply --check`.
Only `--apply` changes source files. It applies `hooks-common.patch` and
both selected adapters together. The current set includes the post-pathlist
hooks. Do not stack it with the older patch series or a locally patched tree.
[Build both projects and register V2](../docs/technical/boundary-v2.md#tested-baseline-and-build)
after applying the patches. Use `make clean` when switching server headers.

## What changes by version

PG18 has no `join_path_setup_hook`. The two branches skipping merge and
hash join emit observations where the decision is made. PG19 and later
use the per-pair `pgs_mask`. A disabled nested loop is still tried.
Full joins can override the merge and hash switches. The observations
describe the join relation, without identifying the input order.

Batch scans and mark/restore changed during 20devel. The index adapter
uses the actual `amhasgetbatch` field. PGXS checks the selected headers
for `amhasgetbatch` and `amcanmarkpos` independently. The proposed index
inherits the same capabilities as a physical one. The upstream ownership
guards remain in force when freeing displaced paths after callbacks.
The helper expects those upstream guards in the source. It can fail on
older minor releases or a later master. Check new revisions with the
[compatibility tests](../tools/compat/README.md).

## Historical 20devel snapshot f03a0f8

For reproducing that snapshot alone, use the following patches in order
on clean `f03a0f8` instead of the current helper. The fourth was optional.

1. [Core hooks](pathprobe-core-hooks.patch)
2. [Ownership](pathprobe-ownership-f03a0f8.patch)
3. [Boundary](pathprobe-boundary-f03a0f8.patch)
4. [Post-dispatch](pathprobe-post-pathlist-hooks.patch)

## Historical V1 build

The following instructions describe the earlier V1 sources and baseline.

```text
target:       PostgreSQL 20devel
baseline:     3be823486f2c9f405fc754ac0ece3ce412aee105 (actual tested baseline)
build define: -DHAVE_PATHPROBE_HOOKS   (add to COPT/CFLAGS for the extension;
                                        stock builds work without the patch,
                                        with reduced probe coverage)
```

```bash
cd postgresql
git checkout 3be8234
git apply pathprobe-core-hooks.patch
./configure ... && make install
```

The extension auto-detects hook availability (stock/patched tiering); the
patch adds the add_path/rel-level observation hooks used by probe1 and
the proposed-path frontier check, and the build_index_paths() decision hook
used for hypothetical-index fate.  The latter is detected separately through
HAVE_PATHPROBE_INDEX_PATH_HOOK, so a server built with an older copy of the
patch still works, without index-build coverage.  Likewise
HAVE_PATHPROBE_REJECTED_DOMINATOR says that the rejected hook gets the old
path that dominated the new one, not the rel's cheapest total path; without
it REJECTED events carry no dominator.  HAVE_PATHPROBE_REMOVED_HOOK says that
add_path() reports the old paths it removed before rejecting the new path;
without it pathprobe cannot drop their path ids (see json-format.md).
