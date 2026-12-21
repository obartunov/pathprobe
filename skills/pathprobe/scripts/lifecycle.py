"""Evidence queries over one V1 result. Path IDs have exactly one run as scope."""
from collections import Counter, defaultdict, deque

from common import check, parse, read, sha

COVER = dict(excluded='join_excluded', skipped='add_path_precheck', rejected='add_path_rejected',
             accepted='add_path_accepted', displaced='add_path_displaced', removed='add_path_removed',
             survived='survived_snapshot')
LINK = dict(rejected=('dominator', 'accepted'), displaced=('displacer', 'accepted'),
            removed=('remover', 'rejected'))
FATES = {'target_not_found', 'not_examined', 'rejected', 'displaced', 'removed', 'survived',
         'survived_at_point', 'unknown', 'inconsistent'}
EDGE = ('outer_path_id', 'inner_path_id', 'subpath_id')
COUNTED = ('accepted', 'rejected', 'displaced', 'removed', 'survived')


def positive(x):
    return type(x) is int and x > 0


def plan_summary(file):
    raw = read(file)
    plan = parse(raw)
    check(isinstance(plan, list) and len(plan) == 1, 'one EXPLAIN (FORMAT JSON) required')
    root = plan[0]['Plan']
    stack = [(root, 'Plan')]
    nodes = []
    while stack:
        node, loc = stack.pop()
        check(isinstance(node['Node Type'], str), 'invalid plan node')
        nodes.append({'at': loc, **{k: node[k] for k in ('Node Type', 'Join Type', 'Inner Unique', 'Relation Name', 'Alias',
                      'Index Name', 'Parent Relationship', 'Plan Rows', 'Startup Cost', 'Total Cost') if k in node}})
        for i, sub in reversed(list(enumerate(node.get('Plans', [])))):
            stack.append((sub, f'{loc}.Plans[{i}]'))
    return dict(sha256=sha(raw), nodes=nodes,
                scope='Separate EXPLAIN. Pairing is caller supplied. No Path ID mapping.')


def candidate_checks(d, problems):
    advisor = d.get('advisor', {})
    check(isinstance(advisor, dict), 'bad advisor')
    if advisor:
        for field in ('truncated', 'atom_truncated'):
            if advisor.get(field) is not False:
                problems.add('advisor.' + field + ' true or unknown')
    for key in ('hypo_indexes', 'candidates'):
        hypo = key == 'hypo_indexes'
        names = set()
        check(isinstance(d.get(key, []), list), 'bad ' + key)
        for h in d.get(key, []):
            name = h['name' if hypo else 'pathname']
            check(isinstance(name, str) and name and name not in names, 'missing or repeated candidate name')
            names.add(name)
            fate = h['fate']
            check(fate in FATES | ({'not_generated'} if hypo else {'survived_upper', 'unknown_after_accept'}),
                  'unknown fate vocabulary')
            check(type(h['injected']) is bool, 'missing injected flag')
            if not h['injected'] and fate not in ('target_not_found', 'not_examined', 'inconsistent', 'unknown'):
                raise ValueError('outcome requires injection')
            if fate in ('inconsistent', 'survived_at_point', 'unknown_after_accept', 'unknown'):
                problems.add(f'{key}/{name}: {fate}')
            counts = h if hypo else h.get('event_counts', {})
            check(all(type(counts.get(k)) is int and counts[k] >= 0 for k in COUNTED), 'invalid candidate counts')
            if fate in ('target_not_found', 'not_examined', 'not_generated'):
                check(not any(counts[k] for k in COUNTED), 'candidate fate contradicts recorded counts')
            if not hypo:
                continue
            check(type(h['in_plan']) is bool, 'missing in_plan flag')
            check(not h['in_plan'] or (h['injected'] and fate not in
                  ('not_generated', 'target_not_found', 'not_examined')), 'impossible final-plan attribution')
            build = h.get('index_build')
            if fate == 'not_generated':
                check(h['injected'] and d.get('coverage', {}).get('index_build') is True and
                      isinstance(build, dict) and type(build.get('generated')) is int and
                      build['generated'] == 0 and
                      any(positive(n) for n in build['calls'].values()),
                      'not_generated lacks a covered zero-output build call')
            if build and h['in_plan']:
                check(positive(build['generated']), 'in_plan without a generated path')


def analyze(d, args):
    check(d['version'] == '1.1' and isinstance(d['events'], list), 'expected PathProbe V1 JSON format 1.1')
    problems = set()
    limits, cov = d.get('limits', {}), d.get('coverage', {})
    check(isinstance(limits, dict) and isinstance(cov, dict), 'bad coverage/limits')
    for key in ('events_truncated', 'summary_truncated'):
        if limits.get(key) is not False:
            problems.add('limits.' + key + ' true or unknown')
    missing = [v for v in COVER.values() if cov.get(v) is not True]
    if d.get('hypo_indexes') and cov.get('index_build') is not True:
        missing.append('index_build')
    if set(cov) and any(type(value) is not bool for value in cov.values()):
        problems.add('invalid coverage flags')
    if missing:
        problems.add('coverage gaps: ' + ', '.join(missing))
    if not d['events']:
        problems.add('no events observed')
    candidate_checks(d, problems)

    nodes, parents, history, seq = {}, defaultdict(list), defaultdict(list), {}
    check(isinstance(d.get('paths', []), list), 'bad paths')
    for n in d.get('paths', []):
        pid = n['path_id']
        check(positive(pid) and pid not in nodes, 'invalid or duplicate path_id')
        check(all(isinstance(n[k], str) for k in ('rel', 'pathtype')), 'invalid path node')
        check(not (n.get('hypothetical_index') and ('index_oid' in n or 'index_name' in n)),
              'fake and real index identity mixed')
        nodes[pid] = n
        children = n.get('child_path_ids', [])
        check(isinstance(children, list), 'bad child_path_ids')
        for child in children + [n[k] for k in EDGE if k in n]:
            check(positive(child) and child != pid, 'invalid child path')
            parents[child].append(pid)
    if not nodes:
        problems.add('no Path graph')
    # Kahn traversal from leaves. Preserve duplicate edges and shared children.
    deps = Counter(p for links in parents.values() for p in links)
    leaves = deque(n for n in nodes if not deps[n])
    seen = 0
    check(set(parents) <= nodes.keys(), 'dangling child edge')
    while leaves:
        seen += 1
        for parent in parents[leaves.popleft()]:
            deps[parent] -= 1
            if deps[parent] == 0:
                leaves.append(parent)
    check(seen == len(nodes), 'cyclic path graph')

    last = 0
    counts, examples = Counter(), defaultdict(list)
    for e in d['events']:
        s, kind, pid = e['seq'], e['kind'], e.get('path_id')
        check(positive(s) and s > last, 'seq must increase within the probe')
        if s != last + 1:
            problems.add('gap in event numbering')
        last = s
        check(kind in COVER and isinstance(e['rel'], str) and isinstance(e['pathtype'], str), 'invalid event')
        if kind in ('excluded', 'skipped'):
            check(pid is None, 'pre-generation event cannot identify a Path')
        elif pid is None:
            problems.add('unidentified materialized path')
        else:
            check(positive(pid) and (not nodes or pid in nodes), 'bad event path_id')
            history[pid].append(e)
        if kind in LINK:
            link, expected = LINK[kind]
            other, at = e.get(link + '_path_id'), e.get(link + '_seq')
            if other is None:
                problems.add('competitor identity missing')
            else:
                check(positive(other) and other != pid and (not nodes or other in nodes), 'bad competitor ID')
            if at is not None:
                check(positive(at) and at in seq and seq[at]['kind'] == expected and
                      seq[at]['path_id'] == other and seq[at]['rel'] == e['rel'], 'invalid competitor event')
            if e.get('decided_by') == 'unknown':
                problems.add('unresolved reconstructed comparison')
        seq[s] = e
        key = (e['rel'], e['pathtype'], kind)
        counts[key] += 1
        if len(examples[key]) < 3:
            examples[key].append(s)

    start = set()
    if args.index is not None:
        start = {pid for pid, n in nodes.items() if n.get('index_name') == args.index}
    elif args.path_id is not None:
        start = {args.path_id} & nodes.keys()
    elif args.label is not None:
        start = {e['path_id'] for e in d['events'] if e.get('label') == args.label and e.get('path_id') in nodes}
    else:
        start = {pid for pid, n in nodes.items() if n.get('index_name') or n.get('hypothetical_index')}
    if not start and any(x is not None for x in (args.index, args.path_id, args.label)):
        problems.add('no matching node observed. Missing evidence cannot establish non-generation')
    unlabeled = sorted({pid for pid, n in nodes.items() if n.get('hypothetical_index') and
                        not any(e.get('label') for e in history[pid])})
    if unlabeled:
        problems.add('unlabeled hypothetical nodes. Inspect their parents. Do not assign an index by elimination')
    ordered = sorted(start)
    queue = deque(ordered)
    found = set(ordered)
    while queue:
        for p in parents[queue.popleft()]:
            if p not in found:
                found.add(p)
                ordered.append(p)
                queue.append(p)
    subset = ordered[:args.limit]
    rows = [dict(rel=r, path=t, kind=k, count=n, example_seq=examples[(r, t, k)])
            for (r, t, k), n in sorted(counts.items())]
    graph = [dict(node=nodes[p], parent_ids=parents[p][:args.limit], parent_count=len(parents[p]),
                  events=history[p][:args.limit], event_count=len(history[p])) for p in subset]
    if len(ordered) > args.limit or len(rows) > args.limit or any(
            len(history[p]) > args.limit or len(parents[p]) > args.limit for p in subset):
        problems.add('display clipped. Narrow the selection or increase --limit')
    report = dict(format='PathProbe JSON 1.1', evidence_limits=sorted(problems),
                  event_count=len(seq), coverage=cov, limits=limits, rels=d.get('rels', {}),
                  unlabeled_hypothetical_nodes=unlabeled[:args.limit],
                  event_groups=rows[:args.limit], matching_nodes=len(start), matches_and_parents=graph,
                  scope='IDs local to this run. survived is a snapshot. decided_by is reconstructed. '
                        'Real final-plan use needs separate plan evidence.')
    for key in ('hypo_indexes', 'candidates', 'advisor'):
        if d.get(key):
            report[key] = d[key]
    return report, counts


def contrast(a, b, reports, counts, limit):
    rows = []
    for key in sorted(set(counts[0]) | set(counts[1])):
        x, y = (c[key] for c in counts)
        if x != y:
            r, t, k = key
            covered = all(d.get('coverage', {}).get(COVER[k]) is True and
                          d.get('limits', {}).get('events_truncated') is False for d in (a, b))
            rows.append(dict(rel=r, path=t, kind=k, observed=[x, y], covered_both=covered))
    query = None
    if isinstance(a.get('query'), str) and isinstance(b.get('query'), str):
        query = a['query'] == b['query']
    return dict(same_query_text=query, same_rel_legend=a.get('rels') == b.get('rels') if
                all(x.get('rels') is not None for x in (a,b)) else None,
                scope='Counts by printed rel and type only. No path matching, controlled conditions or causation implied.',
                limits=[r['evidence_limits'] for r in reports], changes=rows[:limit],
                changes_omitted=max(0, len(rows)-limit))
