"""Small strict JSON reader shared by the offline and lab modes."""
import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 192 * 1024 * 1024


def check(ok, message):
    if not ok:
        raise ValueError(message)


def parse(data):
    def pairs(items):
        obj = {}
        for key, value in items:
            check(key not in obj, 'duplicate JSON member: ' + key[:60])
            obj[key] = value
        return obj

    def finite(value):
        result = float(value)
        check(math.isfinite(result), 'non-finite number')
        return result

    return json.loads(data, object_pairs_hook=pairs, parse_float=finite, parse_constant=finite)


def read(path, size=MAX_BYTES):
    file = Path(path)
    check(file.is_file() and file.stat().st_size <= size, f'expected a regular file <= {size} bytes: {file}')
    return file.read_bytes()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_new(path, data):
    with Path(path).open('xb') as f:
        f.write(data if isinstance(data, bytes) else data.encode('utf-8'))


def pretty(data):
    return json.dumps(data, indent=2, allow_nan=False, ensure_ascii=False) + '\n'
