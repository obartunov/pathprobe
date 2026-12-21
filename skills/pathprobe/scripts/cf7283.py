#!/usr/bin/env python3
"""Replay the pinned CF 7283 v3 catalog example offline. No database or network."""
import argparse
import sys

from common import ROOT, check, parse, read
from study import delta, present, study

HERE = ROOT / 'examples' / 'cf7283'
BASE = '5c6276d533ed519c615c5d60692c95888f171340'
V3 = 'e5a37b50aef1ca40d7fa1f8de180887cabb46945'
INDEX = 'pg_type_oid_index'
CASES = ('base', 'v3', 'hash-off', 'selective')


def load_case(folder, name):
    directory = folder / name
    _, r = study(directory, INDEX)
    check(not r['evidence_limits'], name + ': incomplete V1 evidence')
    check(r['context']['source_revision_supplied'] == (BASE if name == 'base' else V3),
          name + ': unexpected PostgreSQL revision')
    check({'brief.txt', 'control-plan.json'} <= r['files'].keys(), name + ': missing control')
    check(parse(read(directory / 'plan.json')) == parse(read(directory / 'control-plan.json')),
          name + ': JSON EXPLAIN differs from no-hook control')
    r['brief'] = read(directory / 'brief.txt').decode('utf-8')
    return r


def event(r, seq, kind, path_id, **fields):
    e = r['ledger'][seq - 1]
    expected = dict(seq=seq, kind=kind, path_id=path_id, **fields)
    check(all(e.get(k) == v for k, v in expected.items()), f"{r['case']}: unexpected event #{seq}")


def node(r, path_id, kind, **fields):
    n = next((p for p in r['nodes'] if p['path_id'] == path_id), {})
    expected = dict(pathtype=kind, **fields)
    check(all(n.get(k) == v for k, v in expected.items()), f"{r['case']}: unexpected P{path_id}")


def verify_pair(base, v3):
    check(base['sql'] == v3['sql'] and base['settings'] == v3['settings'], 'query or settings differ')
    check(base['brief'] == v3['brief'] and base['brief'].startswith('Hash Left Join\n'),
          'short EXPLAIN differs')
    for r, count, cost, unique in ((base, 19, 54.49, False), (v3, 22, 49.79, True)):
        root = r['separate_explain'][0]
        check((root['Node Type'], root['Join Type']) == ('Hash Join', 'Left') and
              root['Total Cost'] == cost and root['Inner Unique'] is unique and
              r['event_count'] == count, 'unexpected plan or trace length')
    node(base, 2, 'IndexOnlyScan', index_name=INDEX, required_outer=None)
    event(base, 2, 'rejected', 2, dominator_path_id=1)
    node(base, 1, 'SeqScan')
    check(not any(p.get('index_name') == INDEX and p.get('required_outer') for p in base['nodes']),
          'unexpected parameterized base index path')
    node(v3, 3, 'IndexOnlyScan', index_name=INDEX, required_outer=None)
    node(v3, 4, 'IndexOnlyScan', index_name=INDEX, required_outer='{1}')
    event(v3, 4, 'accepted', 3)
    event(v3, 5, 'accepted', 4)
    node(v3, 9, 'Memoize', subpath_id=4)
    node(v3, 8, 'NestLoop', inner_path_id=9)
    node(v3, 6, 'MergeJoin')
    node(v3, 12, 'HashJoin')
    event(v3, 10, 'accepted', 6, cost_total=98.60)
    event(v3, 13, 'rejected', 8, dominator_path_id=6, dominator_seq=10, cost_total=103.26)
    event(v3, 15, 'accepted', 12, cost_total=49.79)
    event(v3, 16, 'displaced', 6, displacer_path_id=12, displacer_seq=15)


def replay(folder=HERE):
    runs = [load_case(folder, name) for name in CASES]
    base, v3, off, selective = runs
    check(base['sql'] == read(folder / 'query.sql').decode().strip().removesuffix(';'), 'SQL differs')
    verify_pair(base, v3)
    check(off['sql'] == v3['sql'] and off['settings'] == dict(v3['settings'], enable_hashjoin='off'),
          'unexpected hash-off conditions')
    check(selective['sql'] == v3['sql'] + " WHERE s.relname = 'pg_class'" and
          selective['settings'] == v3['settings'], 'unexpected selective conditions')
    for r, join, side in ((off, 'Merge Join', 'Right'), (selective, 'Nested Loop', 'Left')):
        root = r['separate_explain'][0]
        check((root['Node Type'], root['Join Type']) == (join, side) and
              any(n.get('Index Name') == INDEX for n in r['separate_explain']), 'unexpected follow-up')
    node(off, 8, 'NestLoop', inner_path_id=9)
    node(off, 9, 'Memoize', subpath_id=4)
    node(off, 4, 'IndexOnlyScan', index_name=INDEX, required_outer='{1}')
    event(off, 14, 'rejected', 8, dominator_path_id=6)
    node(off, 6, 'MergeJoin')
    node(off, 13, 'MergeJoin', outer_path_id=3)
    node(off, 3, 'IndexOnlyScan', index_name=INDEX, required_outer=None)
    event(off, 20, 'displaced', 6, displacer_path_id=13)
    node(selective, 10, 'NestLoop', inner_path_id=6)
    node(selective, 6, 'IndexOnlyScan', index_name=INDEX, required_outer='{1}')
    check(not any(n['Node Type'] == 'Memoize' for n in selective['separate_explain']),
          'unexpected Memoize in selective plan')
    # The Russian study viewer can open each cited event in its raw ledger.
    tours = [
        ('До патча', 'Путь по pg_type_oid_index уступил Seq Scan. '
         'Параметризованного индексного пути в этой трассе нет.', 2, [2, 6, 11, 12, 14]),
        ('С патчем v3', 'Внутри Nested Loop P8 был Memoize P9 над Index Only Scan P4. '
         'Сначала Merge Join P6 отклонил P8 (#13). Позже Hash Join P12 вытеснил сам P6 (#16).',
         8, [4, 5, 10, 13, 15, 16]),
        ('v3 · без Hash Join', 'Победил Merge Right Join с обычным Index Only Scan. '
         'Nested Loop с Memoize снова проиграл (#14).', 8, [10, 14, 19, 20]),
        ('v3 · фильтр по relname', 'Условие по relname изменило запрос. Победил Nested Loop '
         'с параметризованным Index Only Scan во внутренней ветви, без Memoize.', 10, [8, 16, 17]),
    ]
    comparison = ('До и после патча вывод EXPLAIN (COSTS OFF) совпал побайтно. '
                  'В полном плане Total Cost изменился с 54,49 на 49,79, а Inner Unique с false на true.')
    for r, (label, text, focus, seqs) in zip(runs, tours):
        r['tour'] = dict(label=label, text=text, focus=focus, seqs=seqs, start=r is v3)
        if r is base or r is v3:
            r['tour']['comparison'] = comparison
        r['vs_first'] = delta(base, r)
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--html', help='write a new standalone interactive study')
    args = parser.parse_args()
    runs = replay()
    print('CF 7283 v3 | 4/4 JSON plans match their respective no-hook controls.')
    print('Base and v3 | byte-identical EXPLAIN (COSTS OFF)\n' + runs[0]['brief'])
    print('Base | 19 events | Total Cost 54.49 | Inner Unique false | #2 IndexOnlyScan P2 rejected')
    print('v3   | 22 events | Total Cost 49.79 | Inner Unique true | #4 and #5 index paths accepted')
    print('     P8 NestLoop uses P9 Memoize over P4 parameterized IndexOnlyScan.')
    print(' #13 P8 (103.26) rejected by P6 MergeJoin (98.60).')
    print(' #16 P6 displaced by P12 HashJoin (49.79), accepted at #15.')
    print('Hash off | Merge Right Join. The memoized loop still loses.')
    print('Filter   | Nested Loop Left Join with an index-only inner scan, without Memoize.')
    if args.html:
        present(runs, args.html)
        print(args.html)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError) as err:
        sys.exit(f'Cannot verify CF 7283: {err}')
