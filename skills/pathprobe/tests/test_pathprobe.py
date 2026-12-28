"""Offline structural and negative tests. No server, extensions, or network."""
import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from common import parse, read
from evidence import arguments, run
from lifecycle import analyze
from cf7283 import replay, verify_pair
from study import study, verify, delta, present
from capture import simple_sql, specification
from boundary import render, validate_export
from diff import diff
from verify import verify_delta

E = ROOT / 'examples'


def checkfile(f, *args):
    return run(arguments([str(E/f), *map(str, args)]))


def invalid_v1(fn):
    d = parse(read(E/'base/v1.json'))
    fn(d)
    analyze(d, arguments(['unused']))


class Lifecycles(unittest.TestCase):
    def test_bitmap_or_missing_attribution(self):
        r = checkfile('bitmap-or.json')
        self.assertEqual(len(r['unlabeled_hypothetical_nodes']),2)
        self.assertIn('outcome_not_observed',str(r['hypo_indexes']))
        self.assertTrue(r['evidence_limits'])
        parents = [n for n in r['matches_and_parents'] if n['node']['pathtype']=='BitmapHeapScan']
        self.assertEqual(parents[0]['events'][0]['kind'], 'rejected')
        self.assertEqual(r['hypo_indexes'][0]['rejected'],0)

    def test_graph(self):
        r = checkfile('base/v1.json', '--index', 'ex1_orders_customer_idx', '--plan', E/'base/plan.json')
        self.assertEqual(r['evidence_limits'], [])
        self.assertGreaterEqual(r['matching_nodes'], 2)
        paths = r['matches_and_parents']
        seqs = {e['kind'] for n in paths for e in n['events']}
        self.assertTrue({'accepted', 'displaced', 'rejected', 'survived'} <= seqs)
        self.assertTrue(any(x['node'].get('required_outer') for x in paths))
        self.assertTrue(any(n['node']['pathtype']=='MergeJoin' and
                            any(e['kind']=='displaced' and e['other_pathtype']=='HashJoin'
                                for e in n['events']) for n in paths))
        self.assertFalse(any('Index Name' in n for n in r['separate_explain']['nodes']))

    def test_hidden_acceptance(self):
        r = checkfile('reduced.json')
        self.assertFalse(r['coverage']['add_path_accepted'])
        self.assertIn('add_path_displaced', str(r['evidence_limits']))

    def test_event_cap(self):
        r = checkfile('truncated.json')
        self.assertEqual(r['event_count'], 16)
        self.assertIn('events_truncated', str(r['evidence_limits']))

    def test_missing_coverage(self):
        d = parse(read(E/'base/v1.json'))
        del d['coverage'], d['limits']
        r = analyze(d, arguments(['unused']))[0]
        self.assertGreaterEqual(len(r['evidence_limits']), 3)

    def test_name_absent(self):
        r = checkfile('base/v1.json', '--index', 'no_such_index')
        self.assertEqual(r['matching_nodes'], 0)
        self.assertTrue(r['evidence_limits'])

    def test_removed_after_snapshot(self):
        r = checkfile('removed.json','--label','cA')
        history = r['matches_and_parents'][0]['events']
        self.assertEqual([e['kind'] for e in history], ['accepted','survived','removed'])
        peer = checkfile('removed.json','--path-id',history[-1]['remover_path_id'])
        self.assertEqual(peer['matches_and_parents'][0]['events'][0]['kind'], 'rejected')

    def test_hypothetical(self):
        r = checkfile('hypothetical/proposal.json')
        a, b = r['hypo_indexes']
        self.assertTrue(a['in_plan'] and a['injected'])
        self.assertTrue(b['injected'] and not b['in_plan'])
        self.assertEqual(b['fate'], 'not_generated')
        self.assertEqual(b['index_build']['generated'], 0)

    def test_bad_hypo(self):
        for edit in ('coverage', 'injected', 'ignored', 'build'):
            d = parse(read(E/'hypothetical/proposal.json'))
            if edit=='coverage':
                d['coverage']['index_build'] = False
            if edit=='injected':
                d['hypo_indexes'][0]['injected'] = False
            if edit=='ignored':
                d['hypo_indexes'][1]['accepted'] = 1
            if edit=='build':
                d['hypo_indexes'][1]['index_build']['calls']['plain'] = 0
            with self.assertRaises(ValueError):
                analyze(d, arguments(['unused']))

    def test_advisor_flags(self):
        d = parse(read(E/'advisor.json'))
        for k in ('truncated', 'atom_truncated'):
            c = copy.deepcopy(d)
            c['advisor'][k] = True
            r = analyze(c, arguments(['unused']))[0]
            self.assertIn('advisor.'+k, str(r['evidence_limits']))

    def test_invalid_edges_or_event_links(self):
        for edit in (lambda d:d['events'][1].update(seq=1),
                     lambda d:d['paths'][0].update(subpath_id=999),
                     lambda d:d['paths'][0].update(subpath_id=2) or d['paths'][1].update(subpath_id=1),
                     lambda d:d['paths'].append(d['paths'][0]),
                     lambda d:next(x for x in d['events'] if x['kind']=='displaced').update(displacer_seq=1)):
            with self.assertRaises(ValueError):
                invalid_v1(edit)

    def test_no_id_matching(self):
        with self.assertRaises(ValueError):
            checkfile('base/v1.json','--path-id','1','--compare',E/'merge-off/v1.json')
        with self.assertRaises(ValueError):
            checkfile('base/v1.json','--compare',E/'base/raw.json')

    def test_uncovered_comparison(self):
        result = checkfile('base/v1.json','--compare',E/'reduced.json')
        self.assertTrue(any(not row['covered_both'] for row in result['comparison']['changes']))

    def test_output_limits(self):
        r = checkfile('base/v1.json','--limit','1')
        self.assertIn('display clipped', str(r['evidence_limits']))


class Boundaries(unittest.TestCase):
    def test_partial(self):
        c = checkfile('parallel.json','--control',E/'parallel-control.json','--entry','4')['cases'][0]
        self.assertTrue(c['changed_count']['partial'])
        self.assertEqual(c['entry']['operation'],'add_partial_path')
        self.assertEqual(c['entry']['before'],c['entry']['after'])
        self.assertEqual(c['entry']['completion_index'],3)
        self.assertEqual(c['entry']['id'],4)
        self.assertIn('candidate',c['entry'])

    def test_control_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)/'verified.json'
            r = checkfile('base/raw.json','--control',E/'base/control.json','--export',out,'--revision','f03a0f8')
            s = checkfile(out)
            self.assertEqual(s['cases'],r['cases'])
            c = s['cases'][0]
            self.assertEqual(c['ordered_diffs_verified'], c['boundaries']*2)
            self.assertGreater(c['unchanged_with_candidate'],0)
            self.assertEqual(c['serialized_plan_control'],'equal')
            self.assertNotIn('fate',c)

    def test_no_control(self):
        r = checkfile('base/raw.json','--entry','5')
        c = r['cases'][0]
        self.assertEqual(c['serialized_plan_control'],'absent')
        self.assertEqual(c['entry']['id'],5)
        self.assertIn('candidate',c['entry'])
        self.assertEqual(c['entry']['before'],c['entry']['after'])

    def test_unusable_controls(self):
        for path in ('hash-off/control.json','base/raw.json'):
            with self.assertRaises(ValueError):
                checkfile('base/raw.json','--control',E/path)
        with self.assertRaises(ValueError):
            checkfile('base/control.json')

    def test_corrupt_edit(self):
        d = render.build(read(E/'base/raw.json'),'SQL')
        d['cases'][0]['transitions'][0]['diff']['partial']['added_value_count'] += 1
        with self.assertRaises(ValueError):
            validate_export(d)

    def test_corrupt_id_and_input(self):
        for field in ('id', 'candidate','completion_index'):
            d = render.build(read(E/'base/raw.json'),'SQL')
            t = d['cases'][0]['transitions'][0]
            if field=='candidate':
                del t[field]
            else:
                t[field]=10001
            with self.assertRaises(ValueError):
                validate_export(d)

    def test_duplicates_and_reordering(self):
        a,b = {'n':1},{'n':2}
        for before, after in [([a,a],[a]),([a,b],[b,a]),([a],[b]),([],[a,b]),([a],[])]:
            d = diff(before,after)
            verify_delta(before,after,d)
            d['ops'][0]['input'][0] = 4
            with self.assertRaises(ValueError):
                verify_delta(before,after,d)

    def test_inert_sql_and_no_clobber(self):
        with tempfile.TemporaryDirectory() as td:
            sql = Path(td)/'query.sql'
            html = Path(td)/'view.html'
            sql.write_text('</script><b>untrusted text</b>')
            checkfile('base/raw.json','--sql-file',sql,'--html',html)
            self.assertNotIn(sql.read_text(), html.read_text())
            with self.assertRaises(FileExistsError):
                checkfile('base/raw.json','--html',html)

    def test_parse_rejects_bad_json(self):
        for value in ('{"x":0,"x":1}', '[NaN]', '1e9999', '-Infinity'):
            with self.assertRaises(ValueError):
                parse(value)


class CatalogPatch(unittest.TestCase):
    def test_equal_brief_different_search(self):
        base, v3, off, selective = replay()
        self.assertEqual(base['brief'], v3['brief'])
        self.assertTrue(v3['vs_first']['same_sql'])
        self.assertFalse(v3['vs_first']['same_plan_outline'])
        self.assertEqual(off['vs_first']['settings_changes'], {'enable_hashjoin': ['on', 'off']})
        self.assertFalse(selective['vs_first']['same_sql'])
        self.assertEqual(selective['vs_first']['settings_changes'], {})
        self.assertEqual([r['event_count'] for r in (base, v3, off, selective)], [19, 22, 22, 25])

    def test_wrong_competitor(self):
        base, v3, *_ = replay()
        for seq, key in [(13, 'dominator_path_id'), (16, 'displacer_path_id')]:
            wrong = copy.deepcopy(v3)
            wrong['ledger'][seq-1][key] = 1
            with self.assertRaisesRegex(ValueError, 'unexpected event'):
                verify_pair(base, wrong)

    def test_wrong_control(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)/'cf7283'
            shutil.copytree(E/'cf7283', d)
            shutil.copyfile(d/'base/control-plan.json', d/'v3/control-plan.json')
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                replay(d)

    def test_incomplete_brief(self):
        base, v3, *_ = replay()
        v3['brief'] = v3['brief'].rstrip()
        with self.assertRaisesRegex(ValueError, 'short EXPLAIN differs'):
            verify_pair(base, v3)


class Study(unittest.TestCase):
    def test_pair(self):
        a = study(E/'base')[1]
        m = study(E/'merge-off')[1]
        h = study(E/'hash-off')[1]
        self.assertEqual(delta(a,m)['settings_changes'],{'enable_mergejoin':['on','off']})
        self.assertTrue(delta(a,m)['same_plan_outline'])
        self.assertFalse(delta(a,h)['same_plan_outline'])
        self.assertTrue(any(n.get('Index Name')=='ex1_orders_customer_idx' for n in h['separate_explain']))

    def test_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)/'study'
            shutil.copytree(E/'base',d)
            (d/'query.sql').write_text('SELECT 1')
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                verify(d)

    def test_report(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)/'new.html'
            case = study(E/'hypothetical')[1]
            case['sql'] = '</script><b>untrusted text</b>'
            present([case],out)
            self.assertNotIn(case['sql'],out.read_text())
            self.assertNotIn('__REPORT_DATA__',out.read_text())

    def test_query_filter(self):
        self.assertEqual(simple_sql(' SELECT 42; '),'SELECT 42')
        for q in ('select 1; select 2', 'select 1 into t', 'delete from t', 'select 1 -- comment',
                  r'select 1 \q','select pg_sleep(20)', 'with a as (select 1) select * from a'):
            with self.assertRaises(ValueError):
                simple_sql(q)

    def test_spec_contract(self):
        spec = parse(read(E/'indexes.json'))
        self.assertEqual(specification(spec),spec)
        for obj in ({'hypo_sql':[]}, {'advise':True}, {'hypo_indexes':[]},
                    {'hypo_indexes':[spec['hypo_indexes'][0]]*2}):
            with self.assertRaises(ValueError):
                specification(obj)


class BinaryV2(unittest.TestCase):
    def setUp(self):
        self.base = E / 'binary'
        self.data = read(self.base / 'trace.bin')
        self.layout = read(self.base / 'layout.h').decode('ascii')

    def test_stream_and_view(self):
        args = ['binary/trace.bin', '--layout', self.base / 'layout.h']
        stream = checkfile(*args)
        self.assertEqual(stream['format'], 'PPBND001')
        self.assertEqual(stream['cases'][0]['ordered_diffs_verified'], 30)
        with self.assertRaises(ValueError):
            checkfile(*args, '--control', self.base / 'control.json')
        result = checkfile(*args, '--raw-json', self.base / 'raw.json',
                           '--control', self.base / 'control.json')
        self.assertTrue(result['binary_events_verified'])
        self.assertEqual(result['binary_sha256'], stream['sha256'])
        self.assertEqual(result['cases'][0]['serialized_plan_control'], 'equal')

    def test_invalid_framing(self):
        import wire
        with self.assertRaises(ValueError):
            wire.decode(self.data[:-1], self.layout)
        with self.assertRaises(ValueError):
            wire.decode(self.data, self.layout + '\n')
        # Magic, stride, event count, peak, flags, fingerprint, row kind,
        # entry id, return flag and a reserved boundary word.
        for pos in (7, 12, 20, 24, 28, 32, 40, 56, 64, 104):
            data = bytearray(self.data)
            data[pos] ^= 0x80
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                wire.decode(data, self.layout)

    def test_mismatched_sidecar(self):
        import wire
        raw = parse(read(self.base / 'raw.json'))
        raw['events'][0]['id'] += 1
        with self.assertRaises(ValueError):
            wire.paired(self.data, self.layout, raw)

    def test_one_enabled_call(self):
        from capture import batch
        from argparse import Namespace
        args = Namespace(full=False, vary=None, v2=True, v2_json_only=False, max_events=100)
        sql, files = batch(args, 'SELECT 1', None)
        self.assertEqual(sql.count('pathprobe_boundary_capture('), 1)
        self.assertEqual(sql.count('pathprobe_boundary_json('), 1)
        self.assertIn('binary-pair', files)
        args.v2_json_only = True
        sql, files = batch(args, 'SELECT 1', None)
        self.assertNotIn('pathprobe_boundary_capture(', sql)
        self.assertIn('raw.json', files)


if __name__ == '__main__':
    unittest.main()
