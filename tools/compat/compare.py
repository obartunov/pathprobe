#!/usr/bin/env python3
"""Compare the same fixture on vanilla PostgreSQL and a PathProbe build."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'boundary'))
from render import build, require

JOIN = 'SELECT * FROM ex1_orders o JOIN ex1_customers c ON c.id=o.customer_id WHERE c.region=3'
CASES = {
    'index': ('', 'SELECT * FROM ex1_orders WHERE id=123'),
    'bitmap': ('', 'SELECT * FROM ex1_orders WHERE id=12 OR customer_id=777'),
    'join': ('', JOIN),
    'merge_off': ('SET enable_mergejoin=off;', JOIN),
    'hash_off': ('SET enable_hashjoin=off;', JOIN),
    'full': ('SET enable_mergejoin=off; SET enable_hashjoin=off;',
             'SELECT * FROM ex1_orders o FULL JOIN ex1_customers c ON c.id=o.customer_id'),
    'initplan': ('', 'SELECT * FROM ex5_h WHERE a=(SELECT max(id) FROM ex1_customers)'),
    'srf': ('', 'SELECT id, generate_series(1,3) FROM ex5_h WHERE a=10'),
    'parallel': ('SET max_parallel_workers_per_gather=2; SET min_parallel_table_scan_size=0; '
                 'SET parallel_setup_cost=0; SET parallel_tuple_cost=0;', 'SELECT sum(b) FROM ex5_h'),
}


def query(sql):
    return subprocess.check_output(['psql', '-XwqAt', '-v', 'ON_ERROR_STOP=1', '-c', sql])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--baseline', type=Path)
    mode.add_argument('--compare', type=Path)
    args = parser.parse_args()
    version = int(query('SHOW server_version_num'))
    result = {'version': version, 'plans': {}}
    expected = json.loads(args.compare.read_text()) if args.compare else None
    if expected is not None:
        require(expected['version'] == version, 'wrong baseline version')
    operations = set()
    for name, (settings, sql) in CASES.items():
        setup = 'SET max_parallel_workers_per_gather=0; ' + settings
        explain = 'EXPLAIN (FORMAT JSON) ' + sql
        plan = json.loads(query(setup + explain))
        result['plans'][name] = plan
        if expected is None:
            continue
        require(plan == expected['plans'][name], name + ': core plan changed')
        setup += "LOAD 'pathprobe'; SET pathprobe.log_accepted=on; "
        require(json.loads(query(setup + explain)) == plan, name + ': plan changed after LOAD')
        v1 = json.loads(query(setup + 'SELECT pathprobe_json($$' + sql + '$$)'))
        require(v1['events'] and {k for k, v in v1['coverage'].items() if not v} == {'index_build'} and
                not v1['limits']['events_truncated'], name + ': V1 coverage')
        raw, control = [query(setup + 'SELECT pathprobe_boundary_json($$' + sql + '$$,' + on + ')')
                        for on in ('true', 'false')]
        data = build(raw, sql, control)
        tags = data['node_tags']
        require(data['source']['meta']['pg_version_num'] == version, 'version mismatch')
        transitions = data['cases'][0]['transitions']
        for t in transitions:
            operations.add(t['operation'])
            if 'candidate' in t:
                for key in ('tag', 'pathtype'):
                    require(str(t['candidate'][key]) in tags, 'unmapped ' + key)
        print(name, len(v1['events']), 'V1 events,', len(transitions), 'V2 boundaries')
    if args.baseline:
        with args.baseline.open('x') as out:
            json.dump(result, out, indent=2)
    else:
        examples = Path(__file__).resolve().parents[2] / 'skills/pathprobe/examples'
        spec = (examples / 'indexes.json').read_text()
        hypo = json.loads(query("SELECT pathprobe_propose_json('SELECT * FROM ex5_h WHERE a=7', $$"
                                + spec + "$$)"))
        indexes = {h['name']: h for h in hypo['hypo_indexes']}
        require(hypo['coverage']['index_build'] and indexes['on_a']['in_plan'] and
                indexes['on_b']['fate'] == 'not_generated', 'hypothetical index decisions')
        require('add_partial_path' in operations, 'parallel case missed partial paths')
        print('Matched', len(CASES), 'plans on', version, sorted(operations))


if __name__ == '__main__':
    main()
