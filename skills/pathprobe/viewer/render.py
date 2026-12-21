#!/usr/bin/env python3
"""Render one raw pathprobe_boundary_json capture; no database connection."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from diff import diff
from verify import require, same, verify_delta

ROOT = Path(__file__).resolve().parent
SCHEMA = 'pathprobe.boundary.raw/0.1'
OPERATIONS = ('add_path', 'add_partial_path', 'set_rel_pathlist',
              'set_rel_pathlist_callback', 'SS_charge_for_initplans', 'adjust_paths_for_srfs')


def load_raw(content):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'duplicate JSON key: ' + key)
            result[key] = value
        return result

    def bad_number(value):
        raise ValueError('non-finite JSON value: ' + value)

    raw = json.loads(content, object_pairs_hook=pairs, parse_constant=bad_number)
    require(raw['schema'] == SCHEMA and raw['projection'] == 'Boundary-001', 'unsupported raw schema or projection')
    require(isinstance(raw['plan'], str) and isinstance(raw['events'], list), 'raw plan/events')
    return raw


def validate_events(events):
    require(all(type(e['id']) is int for e in events), 'entry ID type')
    require(sorted(e['id'] for e in events) == list(range(1, len(events) + 1)), 'entry IDs')
    for e in events:
        require(e['operation'] in OPERATIONS, 'unknown boundary operation')
        require(('candidate' in e) == (e['operation'] in ('add_path', 'add_partial_path')), 'candidate presence')
        require(same(e['before']['context'], e['after']['context']), 'boundary context changed')
        for side in ('before', 'after'):
            for key in ('regular', 'partial'):
                require(isinstance(e[side][key], list), 'ordered collection expected')


def tag_maps(raw, revision):
    if 'node_tags' in raw or 'rel_kinds' in raw:
        maps = {}
        for key in ('node_tags', 'rel_kinds'):
            names = raw.get(key)
            require(isinstance(names, dict) and
                    all(re.fullmatch(r'[0-9]+', k) and isinstance(v, str) and
                        re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', v)
                        for k, v in names.items()), 'invalid ' + key)
            maps[key] = names
        return maps
    if revision == 'f03a0f8':
        return json.loads((ROOT / 'tags-f03a0f8.json').read_text())
    return {'node_tags': {}, 'rel_kinds': {}}


def build(content, sql, control=None, revision=None):
    raw = load_raw(content)
    validate_events(raw['events'])
    require(raw['events'], 'no observed boundaries: capture=true and a query reaching a supported boundary are required')
    checked_control = None
    if control is not None:
        other = load_raw(control)
        require(raw.get('pg_version_num') == other.get('pg_version_num'), 'different PostgreSQL versions')
        require(not other['events'], 'control must have capture=false')
        require(raw['plan'] == other['plan'], 'capture/control planned statements differ')
        checked_control = other['plan']
    tags = tag_maps(raw, revision)
    transitions = []
    for i, event in enumerate(raw['events'], 1):
        delta = {}
        for key in ('regular', 'partial'):
            a, b = event['before'][key], event['after'][key]
            delta[key] = diff(a, b)
            verify_delta(a, b, delta[key])
        transitions.append({**event, 'completion_index': i, 'diff': delta})
    return {'schema': 'pathprobe.boundary/0.1',
            'source': {'revision': revision or 'not supplied',
                       'raw_sha256': hashlib.sha256(content).hexdigest(),
                       'meta': {'pg_version_num': raw.get('pg_version_num'),
                                'revision_source': 'caller supplied' if revision else 'unknown',
                                'sql_source': 'caller supplied; not authenticated by raw capture',
                                'control_equal': True if control is not None else None}},
            'projection': {'name': raw['projection'], 'limitations': ['Projected values only; no physical Path identity, decision provenance or intermediate history']},
            **tags, 'cases': [{'label': 'capture', 'sql': sql, 'plan': raw['plan'],
                               'control_plan': checked_control, 'transitions': transitions}]}


def render(data):
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    payload = payload.replace('<', '\\u003c').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
    template = (ROOT / 'viewer-template.html').read_text()
    require(template.count('__BOUNDARY_DATA__') == 1, 'bad viewer template')
    return template.replace('__BOUNDARY_DATA__', payload)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('raw', type=Path)
    p.add_argument('--sql-file', type=Path, required=True, help='SQL supplied by caller, not in raw API output')
    p.add_argument('--control', type=Path, help='raw capture=false JSON from the same query/settings')
    p.add_argument('--revision', help='source revision for provenance (f03a0f8 enables legacy tag names)')
    p.add_argument('--output', type=Path, required=True, help='self-contained output HTML')
    p.add_argument('--json-output', type=Path, help='optional normalized JSON with verified diffs')
    a = p.parse_args()
    data = build(a.raw.read_bytes(), a.sql_file.read_text(), a.control.read_bytes() if a.control else None, a.revision)
    a.output.write_text(render(data), encoding='utf-8')
    if a.json_output:
        a.json_output.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')
    print(f"Verified {2 * len(data['cases'][0]['transitions'])} ordered collection comparisons")


if __name__ == '__main__':
    main()
