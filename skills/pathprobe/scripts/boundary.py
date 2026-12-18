"""Validate raw and exported PathProbe V2 evidence. No database access."""
import sys
from collections import Counter

from common import ROOT, parse, check, sha, read, write_new, pretty

sys.path.insert(0, str(ROOT / 'viewer'))
import render
from verify import same, verify_delta

RAW = 'pathprobe.boundary.raw/0.1'
EXPORT = 'pathprobe.boundary/0.1'
LISTS = ('regular', 'partial')


def validate_projection(events):
    def rel(r):
        check(type(r['kind']) is int and isinstance(r['relids'], list) and
              all(type(x) is int for x in r['relids']), 'invalid relation projection')

    def path(p):
        for k in ('tag', 'pathtype', 'disabled_nodes', 'parallel_workers'):
            check(type(p[k]) is int, 'expected integer ' + k)
        for k in ('startup', 'total', 'rows'):
            check(type(p[k]) in (int, float), 'expected numeric ' + k)
        for k in ('required_outer', 'pathkeys'):
            check(isinstance(p[k], list), 'expected array ' + k)
        for k in ('parallel_aware', 'parallel_safe'):
            check(type(p[k]) is bool, 'expected boolean ' + k)
        check(isinstance(p['target']['exprs'], list), 'invalid target')
        check(p['param_rows'] is None or type(p['param_rows']) in (int, float), 'invalid param_rows')
        rel(p['parent'])

    check(isinstance(events, list) and 0 < len(events) <= 10000,
          'no usable boundaries or event limit exceeded. An empty trace can also mean capture was off.')
    render.validate_events(events)
    for e in events:
        rel(e['before']['context'])
        if 'candidate' in e:
            path(e['candidate'])
        for side in ('before', 'after'):
            for key in LISTS:
                for p in e[side][key]:
                    path(p)


def validate_export(data):
    check(data['schema'] == EXPORT and data['projection']['name'] == 'Boundary-001',
          'unsupported export or projection')
    check(isinstance(data['cases'], list) and data['cases'], 'missing cases')
    labels = set()
    for c in data['cases']:
        check(isinstance(c['label'], str) and c['label'] not in labels, 'nonunique case label')
        labels.add(c['label'])
        check(isinstance(c['plan'], str) and c['plan'], 'missing serialized plan')
        if c.get('control_plan') is not None:
            check(c['plan'] == c['control_plan'], 'control and capture differ')
        if data.get('source', {}).get('meta', {}).get('control_equal') is True:
            check(c.get('control_plan') is not None, 'control claim without a control plan')
        validate_projection(c['transitions'])
        for n, t in enumerate(c['transitions'], 1):
            check(type(t['completion_index']) is int and t['completion_index'] == n,
                  'completion order inconsistent')
            for k in LISTS:
                d = t['diff'][k]
                check(all(type(d[x]) is int for x in ('equal_value_count', 'added_value_count',
                                                       'removed_value_count')), 'invalid counts')
                verify_delta(t['before'][k], t['after'][k], d)


def summarize(data, focus=None):
    out = []
    for case in data['cases']:
        events = case['transitions']
        changed = {k: [] for k in LISTS}
        unchanged_inputs = []
        operations = Counter()
        for e in events:
            operations[e['operation']] += 1
            for k in LISTS:
                if not same(e['before'][k], e['after'][k]):
                    changed[k].append(e['id'])
            if 'candidate' in e:
                k = 'regular' if e['operation'] == 'add_path' else 'partial'
                if same(e['before'][k], e['after'][k]):
                    unchanged_inputs.append(e['id'])
        row = dict(case=case['label'], boundaries=len(events), ordered_diffs_verified=2*len(events),
                   operations=dict(operations), changed_count={k: len(ids) for k, ids in changed.items()},
                   changed_entry_examples={k: ids[:8] for k, ids in changed.items()},
                   unchanged_with_candidate=len(unchanged_inputs),
                   unchanged_entry_examples=unchanged_inputs[:8],
                   serialized_plan_control='equal' if case.get('control_plan') is not None else 'absent')
        if focus is not None:
            t = next((e for e in events if e['id'] == focus), None)
            check(t is not None, 'entry is not present in every selected case')
            row['entry'] = t
        out.append(row)
    return out


def inspect_v2(buf, obj, args):
    if obj['schema'] == RAW:
        check(isinstance(obj['plan'], str) and obj['plan'], 'missing serialized plan')
        check(obj['projection'] == 'Boundary-001', 'unknown projection')
        validate_projection(obj['events'])
        sql = read(args.sql_file, 1024*1024).decode() if args.sql_file else '[SQL not provided]'
        control = read(args.control) if args.control else None
        if control is not None:
            parse(control)
        data = render.build(buf, sql, control, args.revision)
        if not args.sql_file:
            data['source']['meta']['sql_source'] = 'not provided'
    else:
        check(not (args.sql_file or args.control or args.revision or args.export),
              'use raw input to supply SQL, revision, control or an export destination')
        data = obj
        validate_export(data)
    report = dict(format=obj['schema'], sha256=sha(buf), cases=summarize(data, args.entry),
                  scope='Ordered projected values only. Candidate fate, physical identity and cause are unobserved.')
    if args.html:
        # Draw from the verified arrays. Keep user-supplied SQL and settings inert.
        write_new(args.html, render.render(data))
    if args.export:
        write_new(args.export, pretty(data))
    return report
