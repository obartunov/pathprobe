# Building main on PostgreSQL 20devel

Use the [tested build sequence](../docs/technical/boundary-v2.md#tested-baseline-and-build)
on a clean `f03a0f8` tree. The first three patches supply the V1 hooks,
preserve path ownership rules and add V2 boundaries. They are required
by the extension in `main`.

Apply [pathprobe-post-pathlist-hooks.patch](pathprobe-post-pathlist-hooks.patch)
**after** those three patches for the VEX-002 observation points. It
runs the new base hook after the optional `set_rel_pathlist_callback`
boundary has closed, even when no ordinary callback is installed.
The join hook runs after dispatch for each input pair. Rebuild the
server and extension with matching headers. Check
`coverage.post_pathlist_dispatch` in a V1 report.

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
