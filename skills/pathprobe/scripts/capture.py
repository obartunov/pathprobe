#!/usr/bin/env python3
"""Record separate planning observations on an explicitly named, disposable local lab."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from common import check, parse, pretty, read, sha, write_new

SWITCHES = ('enable_hashjoin', 'enable_mergejoin', 'enable_nestloop', 'enable_seqscan',
            'enable_indexscan', 'enable_bitmapscan', 'enable_memoize', 'enable_indexonlyscan')
NAME = re.compile(r'[a-zA-Z_][a-zA-Z0-9_]{0,62}')


def simple_sql(text):
    # A narrow convenience filter for already reviewed lab queries, never a sandbox.
    q = text.strip()
    if q.endswith(';'):
        q = q[:-1].rstrip()
    check(0 < len(q.encode()) <= 65536 and re.match(r'^select\b', q, re.ASCII | re.I),
          'supply a reviewed SELECT, at most 65536 UTF-8 bytes')
    check(not any(x in q for x in (';', '\x00', '\\', '--', '/*', '*/', '$')),
          'comments, dollar parameters, escapes or multiple statements are outside the lab subset')
    check(not re.search(r'\b(into|insert|delete|update|merge|copy|call|execute|alter|drop|create|'
                        r'lock|set_config|pg_sleep|nextval|setval)\b', q, re.ASCII | re.I),
          'unexpected clause for a plain lab SELECT')
    return q


def specification(obj):
    check(isinstance(obj, dict) and set(obj) == {'hypo_indexes'}, 'only structured hypo_indexes allowed')
    items = obj['hypo_indexes']
    check(type(items) is list and 1 <= len(items) <= 8, 'expected 1 to 8 test indexes')
    names = set()
    for item in items:
        check(isinstance(item, dict) and set(item) == {'name','relname','columns'},
              'use name, relname and columns only')
        cols = item['columns']
        check(isinstance(cols, list) and 1 <= len(cols) <= 8, 'expected 1 to 8 columns')
        check(all(isinstance(x, str) and NAME.fullmatch(x) for x in [item['name'], item['relname'], *cols]),
              'use simple unqualified identifiers')
        check(item['name'] not in names, 'duplicate hypothetical index name')
        names.add(item['name'])
    return obj


def sqltext(s):
    return "pg_catalog.convert_from(pg_catalog.decode('" + s.encode('utf-8').hex() + "','hex'),'UTF8')"


def batch(a, q, spec):
    text = sqltext(q)
    lines = [
        'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;',
        "SET LOCAL statement_timeout = '15s';", "SET LOCAL lock_timeout = '2s';",
        "SET LOCAL standard_conforming_strings = on;",
        "SET LOCAL pathprobe.agent_mode = on;",
        "SET LOCAL pathprobe.max_query_length = 65536;",
        f"SET LOCAL pathprobe.max_events = {a.max_events};",
        "SET LOCAL pathprobe.max_summary_entries = 128;",
        "SET LOCAL pathprobe.max_advisor_candidates = 8;",
        "SET LOCAL pathprobe.max_hypo_indexes = 8;",
    ]
    if a.full:
        lines.extend(['SET LOCAL pathprobe.log_accepted = on;', 'SET LOCAL pathprobe.min_gap = 0;'])
    if a.vary:
        lines.append('SET LOCAL ' + a.vary + ';')
    # Resolve the installed extension schema on the server. No schema or function text from input.
    lines.append(r"""SELECT n.nspname AS pp_schema, e.extversion AS pp_version
FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_namespace n ON e.extnamespace=n.oid
WHERE e.extname='pathprobe' \gset""")
    # EXPLAIN is a separate baseline plan. Keep SQL inside a hex literal until the server
    # forms the statement. No user text is pasted into a psql command or its argv.
    lines += ["SELECT 'EXPLAIN (FORMAT JSON, SETTINGS TRUE) ' || " + text + r' \gexec',
              'SELECT :"pp_schema".pathprobe_json(' + text + ');']
    files = ['plan.json', 'v1.json']
    if spec is not None:
        lines.append('SELECT :"pp_schema".pathprobe_propose_json(' + text + ',' + sqltext(pretty(spec)) + ');')
        files.append('proposal.json')
    if a.v2:
        lines.append('SELECT :"pp_schema".pathprobe_boundary_json(' + text + ',false);')
        files.append('control.json')
        if a.v2_json_only:
            lines.append('SELECT :"pp_schema".pathprobe_boundary_json(' + text + ',true);')
            files.append('raw.json')
        else:
            # One FROM call yields the stream and its compatibility view.
            lines.append("SELECT pg_catalog.json_build_array(pg_catalog.encode(trace,'hex'),"
                         'raw_json, :"pp_schema".pathprobe_boundary_layout()) '
                         'FROM :"pp_schema".pathprobe_boundary_capture(' + text + ');')
            files.append('binary-pair')
    lines.append("""SELECT pg_catalog.json_build_object(
        'server', current_setting('server_version'), 'pathprobe', :'pp_version',
        'schema', :'pp_schema', 'database', current_database(), 'role', current_user,
        'settings', (SELECT pg_catalog.json_object_agg(name, setting ORDER BY name)
          FROM pg_catalog.pg_settings WHERE category LIKE 'Query Tuning%'
          OR name LIKE 'pathprobe.%' OR name LIKE 'enable_%'
          OR name IN ('work_mem','search_path','max_parallel_workers_per_gather',
                      'hash_mem_multiplier','transaction_read_only','plan_cache_mode',
                      'statement_timeout','lock_timeout','jit','default_statistics_target')));
        ROLLBACK;""")
    files.append('context.json')
    return '\n'.join(lines) + '\n', files


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--lab-host', required=True, help='127.0.0.1 or absolute Unix socket directory')
    p.add_argument('--port', type=int, required=True)
    p.add_argument('--database', required=True, help='simple database name, not a connection string')
    p.add_argument('--user', required=True)
    p.add_argument('--reviewed-lab', action='store_true', required=True,
                   help='trusted query, functions and schema, disposable server only')
    p.add_argument('--sql-file', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True, help='directory that does not exist')
    p.add_argument('--prediction', required=True, help='testable observation expected before capture')
    p.add_argument('--revision', help='caller-supplied PG source revision')
    p.add_argument('--full', action='store_true', help='request SUSET acceptance and unfiltered rejection')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--v2-json-only', action='store_true', help='legacy V2 capture for old installs or wider inputs')
    mode.add_argument('--v2', action='store_true', help='also run superuser V2 in the extension schema')
    p.add_argument('--max-events', type=int, default=10000)
    p.add_argument('--vary', choices=[g+'='+v for g in SWITCHES for v in ('off','on')])
    group = p.add_mutually_exclusive_group()
    group.add_argument('--hypo', type=Path, help='structured btree specification file')
    group.add_argument('--advisor', action='store_true')
    args = p.parse_args(argv)
    args.v2 = args.v2 or args.v2_json_only
    return args


def capture(a):
    host = a.lab_host
    check(host == '127.0.0.1' or (Path(host).is_absolute() and ',' not in host and Path(host).is_dir()),
          'only a named local lab or socket directory is supported')
    check(NAME.fullmatch(a.database) and NAME.fullmatch(a.user), 'simple database and role names required')
    check(1 <= a.port <= 65535 and 16 <= a.max_events <= 10000, 'bad port or event cap')
    check(a.prediction.strip(), 'record a prediction before the run')
    q = simple_sql(read(a.sql_file, 65540).decode('utf-8'))
    spec = specification(parse(read(a.hypo, 32768))) if a.hypo else ({'advise': True} if a.advisor else None)
    query, files = batch(a, q, spec)
    cmd = ['psql', '-X', '-qAt', '-0', '-w', '-v', 'ON_ERROR_STOP=1', '-h', host, '-p',
           str(a.port), '-d', a.database, '-U', a.user]
    env = {k: os.environ[k] for k in ('PATH','HOME','PGPASSFILE','LD_LIBRARY_PATH','LANG') if k in os.environ}
    env.update(PGAPPNAME='pathprobe-lab', PGCLIENTENCODING='UTF8', PGCONNECT_TIMEOUT='4')
    os.umask(0o077)
    a.out.mkdir(mode=0o700, exist_ok=False)
    initial = dict(prediction=a.prediction, query_sha256=sha(q.encode()), requested_switch=a.vary,
                   source_revision_supplied=a.revision, request_full=a.full, request_v2=a.v2, request_binary=a.v2 and not a.v2_json_only,
                   max_events=a.max_events, specification=spec, recorded_before_unix=time.time())
    write_new(a.out/'prediction.json', pretty(initial))
    write_new(a.out/'query.sql', q)
    result = subprocess.run(cmd, input=query.encode(), env=env, capture_output=True, timeout=100)
    if result.returncode:
        # Keep server details local. Avoid echoing SQL or identifiers into the conversation.
        write_new(a.out/'psql-error.txt', result.stderr)
        raise ValueError('lab capture failed. Review the private psql-error.txt locally. No completion manifest.')
    records = result.stdout.split(b'\0')
    check(records[-1] == b'' and len(records) == len(files)+1, 'unexpected psql record framing')
    written = []
    for name, data in zip(files, records):
        obj = parse(data)
        if name == 'binary-pair':
            from wire import paired
            encoded, raw, layout = obj
            trace = bytes.fromhex(encoded)
            paired(trace, layout, parse(raw))
            for fn, body in [('trace.bin',trace), ('layout.h',layout), ('raw.json',raw)]:
                write_new(a.out/fn, body)
                written.append(fn)
            continue
        written.append(name)
        if name in ('v1.json', 'proposal.json'):
            check(obj.get('query') == q and obj['version'] == '1.1', 'V1 identity/format mismatch')
        if name == 'context.json':
            check(obj['settings']['transaction_read_only'] == 'on', 'expected a read-only transaction')
        write_new(a.out/name, data)
    if result.stderr:
        write_new(a.out/'psql-notices.txt', result.stderr)
    manifest = dict(files={fn:sha(read(a.out/fn)) for fn in ['query.sql','prediction.json'] + written},
                    scope='Capture finished. Separate planning calls in one snapshot. Verify the evidence next.')
    write_new(a.out/'manifest.json', pretty(manifest))
    print(pretty(manifest), end='')


if __name__ == '__main__':
    try:
        capture(arguments())
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.SubprocessError) as err:
        sys.exit(f'Capture stopped: {err}')
