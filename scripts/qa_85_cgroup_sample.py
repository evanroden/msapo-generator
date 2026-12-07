"""Sample only public resource counters for an isolated synthetic service."""
import argparse
import json
from pathlib import Path
import time

parser = argparse.ArgumentParser()
parser.add_argument('--pid', type=int, required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--stop', type=Path, required=True)
args = parser.parse_args()
lines = Path(f'/proc/{args.pid}/cgroup').read_text().splitlines()
paths = [line.split(':', 2)[2] for line in lines if line.startswith('0::')]
if len(paths) != 1:
    raise SystemExit('The synthetic service must use one cgroup v2 path.')
cgroup = Path('/sys/fs/cgroup') / paths[0].lstrip('/')
if (cgroup / 'memory.max').read_text().strip() != '536870912':
    raise SystemExit('The expected 512 MiB cgroup was not enforced.')
keys = ('anon', 'file', 'kernel', 'file_dirty', 'file_writeback', 'inactive_file', 'active_file', 'slab')
with args.output.open('w') as output:
    while not args.stop.exists():
        try:
            values = dict(line.split() for line in (cgroup / 'memory.stat').read_text().splitlines())
            status = Path(f'/proc/{args.pid}/status').read_text().splitlines()
            rss = next((int(line.split()[1]) * 1024 for line in status if line.startswith('VmRSS:')), None)
            record = {'time': time.time(), 'current': int((cgroup / 'memory.current').read_text()),
                      'peak': int((cgroup / 'memory.peak').read_text()), 'service_rss': rss,
                      **{key: int(values.get(key, 0)) for key in keys}}
            output.write(json.dumps(record, separators=(',', ':')) + '\n')
            output.flush()
        except (FileNotFoundError, ProcessLookupError):
            break
        time.sleep(0.2)
