#!/usr/bin/env python3
import copy
import json
import unittest

from diff import diff
from render import build, render
from verify import verify_delta


def raw_bytes(events, plan='plan'):
    return json.dumps({'schema': 'pathprobe.boundary.raw/0.1', 'projection': 'Boundary-001',
                       'plan': plan, 'events': events}).encode()


def event():
    before = {'context': {'kind': 0, 'relids': [1]}, 'regular': [{'x': 1}, {'x': 1}], 'partial': []}
    after = copy.deepcopy(before)
    after['regular'].pop()
    return {'id': 1, 'operation': 'add_path', 'before': before, 'after': after, 'candidate': {'x': 2}}


class BoundaryTest(unittest.TestCase):
    def test_diffs(self):
        a, b = {'x': 1}, {'x': 2}
        for before, after in [([], []), ([a, a], [a]), ([a, b], [b, a]), ([a], [b]), ([], [a]), ([a], [])]:
            d = diff(before, after)
            verify_delta(before, after, d)
            bad = copy.deepcopy(d)
            bad['equal_value_count'] += 1
            with self.assertRaises(ValueError):
                verify_delta(before, after, bad)

    def test_render(self):
        e = event()
        data = build(raw_bytes([e]), '</script><script>alert(1)</script>', raw_bytes([]), 'f03a0f8')
        t = data['cases'][0]['transitions'][0]
        self.assertEqual({k: v for k, v in t.items() if k not in ('diff', 'completion_index')}, e)
        self.assertEqual(t['diff']['regular']['removed_value_count'], 1)
        self.assertNotIn('</script><script>alert(1)</script>', render(data))
        self.assertTrue(data['source']['meta']['control_equal'])
        self.assertEqual(build(raw_bytes([e]), 'select 1')['node_tags'], {})

    def test_build_local_tags(self):
        raw = dict(json.loads(raw_bytes([event()])), pg_version_num=180007,
                   node_tags={'279': 'Path'}, rel_kinds={'0': 'RELOPT_BASEREL'})
        data = build(json.dumps(raw).encode(), 'select 1', revision='f03a0f8')
        self.assertEqual(data['node_tags'], {'279': 'Path'})
        self.assertEqual(data['source']['meta']['pg_version_num'], 180007)
        with self.assertRaises(ValueError):
            build(json.dumps(raw).encode(), 'select 1', json.dumps(dict(raw, events=[], pg_version_num=190000)).encode())
        raw['node_tags']['279'] = '<script>'
        with self.assertRaises(ValueError):
            build(json.dumps(raw).encode(), 'select 1')
        self.assertEqual(build(raw_bytes([event()]), 'q', revision='unknown')['node_tags'], {})

    def test_invalid(self):
        e = event()
        for bad in [[], [dict(e, id=2)], [dict(e, operation='unknown')], [{k: v for k, v in e.items() if k != 'candidate'}]]:
            with self.assertRaises(ValueError):
                build(raw_bytes(bad), 'select 1')
        with self.assertRaises(ValueError):
            build(raw_bytes([e]), 'select 1', raw_bytes([], 'different'))
        with self.assertRaises(ValueError):
            build(raw_bytes([e]), 'select 1', raw_bytes([e]))


if __name__ == '__main__':
    unittest.main()
