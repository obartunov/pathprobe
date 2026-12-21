# Checking a PostgreSQL port

Run on a disposable server as a lab superuser. Use matching `PATH`, `PGHOST`,
`PGPORT`, `PGUSER`, `PGDATABASE` and `PG_CONFIG`. Start in the PathProbe root.
Use the same PostgreSQL source revision, configure flags, database contents,
statistics, role and settings in each pair. The baseline uses a clean server
binary without PathProbe hooks. Use a fresh database for the fixture.

```sh
psql -X -v ON_ERROR_STOP=1 -f skills/pathprobe/experiments/lab.sql
python3 tools/compat/compare.py --baseline /tmp/plans-18.json
```

Stop the clean instance. Build the [patched server and extension](../../docs/technical/boundary-v2.md#tested-baseline-and-build)
in a separate prefix. For builds of the **same revision and configuration**
with only these planner changes, start the patched binary on that test
cluster. Never switch major versions on the same data directory. Register
V1 and V2 once. Keep the extension out of preload libraries.

```sh
export PG_CONFIG=/path/to/install/bin/pg_config
export PATH="$(dirname "$PG_CONFIG"):$PATH"
psql -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION pathprobe' -f tools/boundary/install.sql
python3 tools/compat/compare.py --compare /tmp/plans-18.json
make PG_CONFIG="$PG_CONFIG" installcheck
sh examples/run_all.sh
python3 -B tools/boundary/test_render.py
python3 -B skills/pathprobe/tests/test_pathprobe.py
```

The comparison uses nine queries. It compares JSON plans including costs
before and after `LOAD` with the original server. It checks V1 coverage,
V2 plan equality with capture disabled, ordered diffs and tag names.
The parallel case must observe partial paths. A separate proposal checks
the index on `a` enters the plan and the one on `b` is never generated.
Run the PostgreSQL core tests from the configured PostgreSQL source tree
with `make -C src/test/regress installcheck-parallel`.

## Ownership

The test module is built separately. Load it in a fresh session on the
same machine where the server can read the module. No permanent function
or extension object is needed for the fixture.

```sh
make -C tools/compat PG_CONFIG="$PG_CONFIG" clean all
psql -X -v ON_ERROR_STOP=1 -v module="$PWD/tools/compat/ownership" <<'SQL'
LOAD 'pathprobe';
CREATE FUNCTION pg_temp.check_path_ownership() RETURNS boolean
  AS :'module', 'check_path_ownership' LANGUAGE C;
SELECT pg_temp.check_path_ownership();
SQL
```

The module measures memory released from a dedicated context in eight
cases. It varies ownership, plain versus index path, and initial rejection
versus later displacement. Only plain paths owned by the competing
relation may be recycled. The module checks the V1 hooks are active.
