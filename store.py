"""The record files of the mesh logger.

    data/YYYY-MM.jsonl        the current month, one JSON record per line, only ever appended to
    data/YYYY-MM.jsonl.gz     a closed month, gzip-compressed as one block (what a browser can read by itself)

Every record has "t" (host time, ISO with the UTC offset) and "k" (its kind). Standard library only,
so the reader runs under the system Python and the logger under the meshtastic environment.
"""
import datetime
import gzip
import json
import os
import pathlib
import threading

DATA = pathlib.Path(__file__).resolve().parent / 'data'
SOCKET = pathlib.Path(os.environ.get('XDG_RUNTIME_DIR', DATA)) / 'meshlog.sock'


def now():
    return datetime.datetime.now().astimezone()


class Writer:
    """Appends records; one write per record, so a crash can only leave a broken last line"""

    def __init__(self, data=DATA):
        self.data, self.month, self.fd, self.count = pathlib.Path(data), None, None, 0
        self.lock = threading.Lock()
        self.data.mkdir(exist_ok=True)

    def write(self, kind, **fields):
        with self.lock:
            t = now()
            if t.strftime('%Y-%m') != self.month:
                self._open(t.strftime('%Y-%m'))
            line = json.dumps({'t': t.isoformat(timespec='milliseconds'), 'k': kind, **fields},
                              separators=(',', ':'), ensure_ascii=False)
            os.write(self.fd, line.encode() + b'\n')
            self.count += 1

    def _open(self, month):
        if self.fd is not None:
            os.close(self.fd)
        self.path = self.data / f'{month}.jsonl'
        self.fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
        self.month = month
        size = os.fstat(self.fd).st_size
        if size and os.pread(self.fd, 1, size - 1) != b'\n':
            os.write(self.fd, b'\n')  # a line cut short by a crash: the next record starts on its own line
        close_months(self.data, month)


def close_months(data, current):
    """Compress the files of earlier months. A month that already has a compressed file is rewritten with the new
    lines added, so that the file stays a single gzip block."""
    for path in sorted(data.glob('*.jsonl')):
        if path.stem < current:
            raw = path.read_bytes()
            if raw and not raw.endswith(b'\n'):
                raw += b'\n'   # a line cut short must not swallow the first line of what follows
            target = path.with_name(path.name + '.gz')
            if target.exists():
                raw = gzip.decompress(target.read_bytes()) + raw
            tmp = target.with_name(target.name + '.tmp')
            with open(tmp, 'wb') as out:
                out.write(gzip.compress(raw, 9))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, target)
            path.unlink()


def files(data=DATA, since=None):
    """Record files in time order (the compressed part of a month before its plain part)"""
    first = since.strftime('%Y-%m') if since else ''
    found = [p for p in pathlib.Path(data).glob('*.jsonl*') if p.name.endswith(('.jsonl', '.jsonl.gz'))]
    return [p for p in sorted(found, key=lambda p: (p.name[:7], p.suffix != '.gz')) if p.name[:7] >= first]


def records(since=None, until=None, kinds=None, data=DATA):
    """Records in time order, each with "_t" (its time as a datetime). Broken lines are skipped."""
    for path in files(data, since):
        with (gzip.open(path, 'rt', encoding='utf8') if path.suffix == '.gz' else open(path, encoding='utf8')) as f:
            for line in f:
                try:
                    r = json.loads(line)
                    t = datetime.datetime.fromisoformat(r['t'])
                except (ValueError, KeyError, TypeError):
                    continue
                if (kinds and r.get('k') not in kinds) or (since and t < since) or (until and t > until):
                    continue
                r['_t'] = t
                yield r
