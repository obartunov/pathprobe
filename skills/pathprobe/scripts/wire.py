"""Decode the shared V2 format. No PostgreSQL headers or executable input."""
import argparse
import hashlib
import json
import math
import re
import struct
import sys

from common import read

OPS = ('', 'add_path', 'add_partial_path', 'set_rel_pathlist',
       'SS_charge_for_initplans', 'adjust_paths_for_srfs')
HEADER = struct.Struct('<8s6I8s')
ROW = struct.Struct('<22Q')
MAX_BYTES = HEADER.size + ROW.size * 16384


def check(ok):
    if not ok:
        raise ValueError('incomplete or inconsistent PPBND001 stream or mismatched layout')


def signed(value, width=32):
    check(value < (1 << width))
    return value - (1 << width) if value & (1 << (width - 1)) else value


def bits(value):
    return [i for i in range(64) if value >> i & 1]


def num(value):
    x = struct.unpack('<d', struct.pack('<Q', value))[0]
    check(math.isfinite(x))
    return int(x) if x.is_integer() and abs(x) < 1e15 else x


def rel(kind, mask):
    return dict(kind=kind, relids=bits(mask))


def decode(data, layout):
    check(len(data) >= HEADER.size)
    magic, version, stride, count, completed, peak, flags, fingerprint = HEADER.unpack_from(data)
    check(magic == b'PPBND001' and 180000 <= version < 210000 and stride == ROW.size and not flags)
    check(0 < count <= 16384 and 0 < peak <= 32 and len(data) == HEADER.size + count * stride)
    check(fingerprint == hashlib.sha256(layout.encode('ascii')).digest()[:8])
    tags = {k: int(v) for k, v in re.findall(r'^#define T_(\w+) (\d+)$', layout, re.M)}
    check({'Var', 'IndexPath', 'CustomPath'} <= tags.keys())
    rows = ROW.iter_unpack(memoryview(data)[HEADER.size:])

    def take(kind):
        a = next(rows, None)
        check(a and a[0] == kind)
        if kind == 2:
            check(a[1] != tags['CustomPath'])
            check(a[9] <= 1 and a[10] <= 1 and a[13] <= 1 and a[15] <= 16 and a[19] <= 16)
            if not a[13]:
                check(not any(a[12:15]))
            if a[1] != tags['IndexPath']:
                check(not any(a[20:]))
        elif kind == 3:
            check(a[3] <= 1 and a[7] <= 16 and not any(a[8:]))
        elif kind == 4:
            check(not any(a[9 if a[1] == tags['Var'] else 2:]))
        return a

    def expr():
        a = take(4)
        if a[1] != tags['Var']:
            return dict(tag=a[1], projection='tag_only')
        return dict(tag=a[1], varno=signed(a[2]), attno=signed(a[3], 16), type=a[4],
                    typmod=signed(a[5]), collation=a[6], level=a[7], nullingrels=bits(a[8]))

    def key():
        a = take(3)
        ec = dict(relids=bits(a[4]), sortref=a[5], collation=a[6], members=[expr() for _ in range(a[7])])
        return dict(opfamily=a[1], cmptype=signed(a[2]), nulls_first=bool(a[3]), ec=ec)

    def path():
        a = take(2)
        p = dict(tag=a[1], pathtype=a[2], parent=rel(a[3], a[4]), rows=num(a[5]),
                 disabled_nodes=signed(a[6]), startup=num(a[7]), total=num(a[8]),
                 parallel_aware=bool(a[9]), parallel_safe=bool(a[10]), parallel_workers=signed(a[11]),
                 required_outer=bits(a[12]), param_rows=num(a[14]) if a[13] else None,
                 pathkeys=[key() for _ in range(a[15])],
                 target=dict(width=signed(a[16]), startup=num(a[17]), per_tuple=num(a[18]),
                             exprs=[expr() for _ in range(a[19])]))
        if a[1] == tags['IndexPath']:
            p['index'] = dict(oid=a[20], scandir=signed(a[21]))
        return p

    events, stack = [], []
    entered = deepest = 0
    for a in rows:
        check(a[0] == 1 and 1 <= a[1] <= 5 and a[3] in (0, 1))
        check(a[6] <= 16 and a[7] <= 16 and not any(a[8:]))
        op, entry, leave = a[1:4]
        if leave:
            check(stack)
            event = stack.pop()
            check(event['id'] == entry and event['operation'] == OPS[op])
        else:
            entered += 1
            check(entry == entered and len(stack) < 32)
            event = dict(id=entry, operation=OPS[op])
            if op <= 2:
                event['candidate'] = path()
            stack.append(event)
            deepest = max(deepest, len(stack))
        event['after' if leave else 'before'] = dict(
            context=rel(a[4], a[5]), regular=[path() for _ in range(a[6])],
            partial=[path() for _ in range(a[7])])
        if leave:
            events.append(event)
    check(not stack and events and len(events) == completed and peak == deepest)
    return events


def paired(data, layout, raw):
    events = decode(data, layout)
    check(isinstance(raw, dict) and raw.get('schema') == 'pathprobe.boundary.raw/0.1')
    check(raw.get('projection') == 'Boundary-001')
    check(raw.get('pg_version_num') == int.from_bytes(data[8:12], 'little'))
    check(json.dumps(events, sort_keys=True, allow_nan=False) ==
          json.dumps(raw.get('events'), sort_keys=True, allow_nan=False))
    return events


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace')
    parser.add_argument('layout')
    args = parser.parse_args()
    try:
        print(json.dumps(decode(read(args.trace, MAX_BYTES), read(args.layout, 65536).decode('ascii')), indent=2))
    except (OSError, ValueError) as err:
        sys.exit(f'Cannot decode trace: {err}')
