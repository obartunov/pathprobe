# Capture a V2 stream without patching PostgreSQL

The standalone Linux observer attaches ten uprobes (entry and return for
five planner functions) to one backend opened by libpq. It checks the
server version and local executable inode. It runs one EXPLAIN in a read-only
transaction, detaches and writes [PPBND001](FORMAT.md) to stdout. The
extension and its SQL functions are unnecessary for this route.

Use an isolated, authorized x86-64 lab with a local Unix socket, a kernel
supporting BPF attach cookies, permission to read the backend executable
and load tracing programs, libbpf 1.x, Clang with BPF support, and matching
PostgreSQL headers and libpq. Check that the five symbols in `common.h` are
present and get called. Compiler inlining, stripped binaries and third-party
callbacks can affect coverage. A successful decode alone cannot prove it.
Only use a trusted, reviewed SELECT. Planning may invoke user code.

Build from the repository root with the target installation first on PATH.
Use a fresh directory per build and keep its generated headers with the
BPF object and loader. Never supply arbitrary headers as C source.

```sh
set -eu
d=tools/boundary/wire
b=$(mktemp -d)
python3 "$d/layout.py" "$(pg_config --includedir-server)" "$b" cc
# Use a clean copy so a previous PGXS layout cannot shadow the target.
cp "$d/"*.c "$d/common.h" "$d/projection.h" "$b/"
clang -O2 -g -target bpf -D__TARGET_ARCH_x86 -I/usr/include/x86_64-linux-gnu \
  -c "$b/boundary.bpf.c" -o "$b/boundary.o"
cc -O2 -Wall -I"$(pg_config --includedir)" "$b/observe.c" \
  -L"$(pg_config --libdir)" -lpq -lbpf -lelf -lz -o "$b/observe"
```

Set PGHOST to the socket directory and PGPORT, PGUSER and PGDATABASE for
the disposable lab. The process must see the real backend PID and binary in
its own namespaces. Use a direct connection without a pooler. For example,

```sh
umask 077
"$b/observe" "$(pg_config --bindir)/postgres" "$b/boundary.o" \
  < skills/pathprobe/examples/binary/query.sql > "$b/trace.bin"
python3 -B skills/pathprobe/scripts/evidence.py "$b/trace.bin" --layout "$b/layout.h"
```

Save the build revision, query, settings and server identity separately.
Discard output on failure. This command includes setup and teardown. For
planner-only timings see the [measurement harness](../../../experiments/binary-v2/README.md).
