#!/usr/bin/env python3
"""Check or install the current PathProbe hooks in a PostgreSQL Git checkout."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def check_joins(source):
    for method, tag in [('nestloop', 'NestLoop'), ('mergejoin', 'MergeJoin'),
                        ('hashjoin', 'HashJoin')]:
        body = source.partition('\ntry_' + method + '_path(')[2].partition('\n}')[0]
        labels = re.findall(r'pathprobe_path_skipped_hook\(joinrel,\s*T_(\w+),', body)
        if labels != [tag]:
            raise SystemExit(f'Unexpected precheck observation in try_{method}_path: {labels}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('postgres', type=Path, help='PostgreSQL source root')
    parser.add_argument('--apply', action='store_true', help='write files after successful checks')
    args = parser.parse_args()
    root = args.postgres.resolve()
    match = re.search(r'AC_INIT\(\[PostgreSQL\],\s*\[(\d+)', (root / 'configure.ac').read_text())
    if not match or match[1] not in ('18', '19', '20'):
        parser.error('expected a PostgreSQL 18, 19 or 20devel source tree')
    version = match[1]
    batch = 'amhasgetbatch' in (root / 'src/include/nodes/pathnodes.h').read_text()
    patches = ['hooks-common', 'joins-18' if version == '18' else 'joins-19plus',
               'index-20' if batch else 'index-18-19']
    files = [HERE / (name + '.patch') for name in patches]
    print('PostgreSQL', version, *patches, flush=True)
    # Rehearse on just the affected sources. Similar precheck blocks can
    # accept the wrong hunk after upstream changes, even with git apply.
    with tempfile.TemporaryDirectory() as work:
        for patch in files:
            for name in re.findall(r'^--- a/(src/[\w./]+)$', patch.read_text(), re.M):
                out = Path(work) / name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes((root / name).read_bytes())
        subprocess.run(['git', 'apply', '--whitespace=error', *files], cwd=work, check=True)
        optimizer = Path(work) / 'src/backend/optimizer'
        check_joins((optimizer / 'path/joinpath.c').read_text())
        paths = (optimizer / 'util/pathnode.c').read_text()
        for name in ('old_path', 'new_path', 'dpath'):
            guard = rf'!IsA\({name}, IndexPath\) &&\s*{name}->parent == parent_rel\)\s*pfree\({name}\);'
            if not re.search(guard, paths):
                raise SystemExit('Missing path ownership guard for ' + name)
    subprocess.run(['git', 'apply', '--check', *files], cwd=root, check=True)
    if args.apply:
        subprocess.run(['git', 'apply', *files], cwd=root, check=True)
    print('Applied.' if args.apply else 'Check passed. No source files changed.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'PathProbe patch check failed: {error}')
