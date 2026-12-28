#!/usr/bin/env python3
"""Verify one or several capture directories and summarize their evidence."""
import argparse
import json
from pathlib import Path
import sys
from collections import Counter

from common import ROOT, check, parse, pretty, read, sha, write_new
from evidence import arguments, run

REQUIRED = {'v1.json', 'context.json', 'plan.json', 'query.sql', 'prediction.json'}


def verify(directory):
    def part(name):
        p = directory / name
        check(not p.is_symlink(), 'unexpected symlink in capture')
        return read(p)

    manifest = parse(part('manifest.json'))['files']
    check(isinstance(manifest, dict) and REQUIRED <= manifest.keys() <= REQUIRED | {
        'raw.json', 'control.json', 'trace.bin', 'layout.h', 'proposal.json', 'brief.txt', 'control-plan.json'}, 'unexpected capture file set')
    for name in manifest:
        check(sha(part(name)) == manifest[name], 'digest mismatch for ' + name)
    expected = parse(part('prediction.json'))
    check(expected['query_sha256'] == manifest['query.sql'], 'prediction SQL mismatch')
    check(bool(expected['request_v2']) == ('raw.json' in manifest) == ('control.json' in manifest),
          'missing or unexpected V2 pair')
    check(bool(expected.get('request_binary')) == ('trace.bin' in manifest) == ('layout.h' in manifest),
          'missing or unexpected binary pair')
    if 'trace.bin' in manifest:
        from wire import paired
        check('raw.json' in manifest, 'missing binary compatibility view')
        paired(part('trace.bin'), part('layout.h').decode('ascii'), parse(part('raw.json')))
    check((expected['specification'] is not None) == ('proposal.json' in manifest),
          'missing or unexpected proposal')
    sql = part('query.sql').decode()
    for name in ('v1.json', 'proposal.json'):
        if name in manifest:
            check(parse(part(name))['query'] == sql, 'query text differs in ' + name)
    return expected, parse(part('context.json')), manifest, sql


def study(directory, index=None, label=None):
    pred, ctx, files, sql = verify(directory)
    options = ['--index', index] if index else []
    v = run(arguments([str(directory/'v1.json'), '--plan', str(directory/'plan.json'), *options,
                       '--limit', '80']))
    issues = v['evidence_limits']
    meta = {k: ctx[k] for k in ('server', 'pathprobe', 'schema', 'database', 'role')}
    meta['source_revision_supplied'] = pred['source_revision_supplied']
    meta['specification'] = pred['specification']
    settings = ctx['settings']
    if settings.get('transaction_read_only') != 'on':
        issues.append('transaction read-only status unconfirmed')
    if pred['requested_switch']:
        key, value = pred['requested_switch'].split('=')
        if settings.get(key) != value:
            issues.append('requested switch not confirmed')
    paths = []
    for row in v['matches_and_parents']:
        node = row['node']
        paths.append(dict(node=node, events=row['events'], parent_ids=row['parent_ids']))
    raw = parse(read(directory/'v1.json'))
    totals = Counter(e['kind'] for e in raw['events'])
    out = dict(case=label or directory.name, prediction=pred['prediction'],
               query_sha256=files['query.sql'], context=meta, requested_switch=pred['requested_switch'],
               evidence_limits=issues, event_count=v['event_count'], counts=dict(totals),
               separate_explain=v['separate_explain']['nodes'], index=index, paths=paths)
    if 'raw.json' in files:
        result = run(arguments([str(directory/'raw.json'), '--control', str(directory/'control.json')]))
        out['v2'] = result['cases'][0]
        out['v2']['binary_events_verified'] = 'trace.bin' in files
    if 'proposal.json' in files:
        result = run(arguments([str(directory/'proposal.json')]))
        out['proposal'] = {k: result[k] for k in ('advisor', 'hypo_indexes', 'candidates', 'evidence_limits')
                           if k in result}
    human = dict(out, sql=sql, settings=settings, coverage=v['coverage'],
                 ledger=raw['events'], nodes=raw['paths'], files=files)
    return out, human


def delta(first, other):
    def changes(a, b):
        return {k:[a.get(k), b.get(k)] for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)}
    return dict(case=other['case'], same_sql=first['sql'] == other['sql'],
                context_changes=changes(first['context'], other['context']),
                settings_changes=changes(first['settings'], other['settings']),
                same_plan_outline=first['separate_explain'] == other['separate_explain'])


def present(reports, path):
    template = (ROOT / 'viewer' / 'study.html').read_text(encoding='utf-8')
    data = json.dumps(reports, ensure_ascii=True, allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
    check(template.count('__REPORT_DATA__') == 1, 'bad template')
    write_new(path, template.replace('__REPORT_DATA__', data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    parser.add_argument('--index', help='real index to follow in each run separately')
    parser.add_argument('--html', type=Path, help='create a new private, standalone study')
    args = parser.parse_args()
    pairs = [study(d, args.index) for d in args.runs]
    reports, display = map(list, zip(*pairs))
    for r, h in zip(reports, display):
        r['vs_first'] = h['vs_first'] = delta(display[0], h)
    if args.html:
        present(display, args.html)
    print(pretty(dict(scope='Files verified against their local manifests. No attestation of origin, '
                            'statistics, runtime, or cross-run identity. Compare each arm with the first.',
                      reports=reports)), end='')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as err:
        sys.exit(f'Cannot verify study: {err}')
