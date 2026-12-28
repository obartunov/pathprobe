#!/usr/bin/env python3
"""Read one PathProbe binary or JSON trace. All analysis is offline."""
import argparse
import sys
from pathlib import Path

from boundary import RAW, EXPORT, inspect_v2
from common import check, parse, pretty, read, sha
from lifecycle import analyze, contrast, plan_summary


def load_result(path):
    raw = read(path)
    obj = parse(raw)
    check(isinstance(obj, dict), 'input must be a PathProbe object, not just EXPLAIN')
    return raw, obj


def binary(args):
    import wire
    from boundary import LISTS, render, summarize, validate_projection, verify_delta

    check(args.layout, 'binary input requires --layout from the same build')
    check(not any((args.plan, args.index, args.path_id is not None, args.label, args.compare,
                   args.other_plan)), 'V1 options on binary input')
    data = read(args.trace, wire.MAX_BYTES)
    layout = read(args.layout, 65536).decode('ascii')
    if args.raw_json:
        buf, raw = load_result(args.raw_json)
        wire.paired(data, layout, raw)
        result = inspect_v2(buf, raw, args)
        result['binary_sha256'] = sha(data)
        result['binary_events_verified'] = True
        return result

    check(not any((args.html, args.export, args.sql_file, args.control, args.revision)),
          'binary streams omit the plan. Provide --raw-json from the same capture for the viewer')
    events = wire.decode(data, layout)
    validate_projection(events)
    for i, event in enumerate(events, 1):
        event['completion_index'] = i
        event['diff'] = {}
        for key in LISTS:
            a, b = event['before'][key], event['after'][key]
            delta = render.diff(a, b)
            verify_delta(a, b, delta)
            event['diff'][key] = delta
    cases = summarize({'cases': [{'label':'binary', 'transitions':events}]}, args.entry)
    return dict(format='PPBND001', sha256=sha(data), cases=cases,
                pg_version_num=int.from_bytes(data[8:12], 'little'),
                scope='Ordered values only. No plan, physical identity or decision provenance in this stream.')


def run(args):
    if args.layout or args.raw_json or args.trace.suffix == '.bin':
        return binary(args)
    buf, data = load_result(args.trace)
    if 'schema' in data:
        check(data['schema'] in (RAW, EXPORT), 'unsupported V2 schema')
        check(all(x is None for x in (args.plan, args.index, args.path_id, args.label, args.compare,
                                      args.other_plan)), 'V1 options on V2. Inspect each V2 trace separately.')
        return inspect_v2(buf, data, args)
    check(all(x is None for x in (args.html, args.export, args.entry, args.revision, args.sql_file, args.control)),
          'V2 options on V1')
    report, counts = analyze(data, args)
    report['sha256'] = sha(buf)
    if args.plan:
        report['separate_explain'] = plan_summary(args.plan)
    if not args.compare:
        check(args.other_plan is None, '--other-plan requires --compare')
        return report
    check(args.path_id is None, 'path_id is run-local. Compare a name or label instead')
    otherbuf, other = load_result(args.compare)
    check('schema' not in other, 'cannot align V1 and V2 traces')
    second, othercounts = analyze(other, args)
    second['sha256'] = sha(otherbuf)
    if args.other_plan:
        second['separate_explain'] = plan_summary(args.other_plan)
    return dict(comparison=contrast(data, other, [report, second], [counts, othercounts], args.limit),
                runs=[report, second])


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('trace', type=Path)
    p.add_argument('--limit', type=int, default=40, help='V1 display cap per section (default 40)')
    v1 = p.add_argument_group('V1')
    g = v1.add_mutually_exclusive_group()
    g.add_argument('--index', help='exact real index name. Follow explicit parents')
    g.add_argument('--path-id', type=int)
    g.add_argument('--label', help='exact V1 event label, e.g. hypo:by_account')
    v1.add_argument('--plan', type=Path, help='separate EXPLAIN (FORMAT JSON)')
    v1.add_argument('--compare', type=Path, help='second V1 trace')
    v1.add_argument('--other-plan', type=Path)
    v2 = p.add_argument_group('V2')
    v2.add_argument('--layout', type=Path, help='layout.h for a PPBND001 trace')
    v2.add_argument('--raw-json', type=Path, help='matching plan-bearing V2 JSON for binary input')
    v2.add_argument('--entry', type=int, help='include one transition with entry ID N in each case')
    v2.add_argument('--html', type=Path, help='new self-contained viewer')
    v2.add_argument('--export', type=Path, help='new normalized JSON from raw input')
    v2.add_argument('--sql-file', type=Path, help='caller-provided SQL for raw input')
    v2.add_argument('--control', type=Path, help='raw capture=false JSON')
    v2.add_argument('--revision', help='caller-supplied revision (f03a0f8 enables legacy tag names)')
    args = p.parse_args(argv)
    if args.limit < 1:
        p.error('--limit must be positive')
    return args


if __name__ == '__main__':
    try:
        sys.stdout.write(pretty(run(arguments())))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as err:
        sys.exit(f'Cannot verify evidence: {err}')
