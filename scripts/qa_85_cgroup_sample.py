"""Sample only public resource counters for an isolated synthetic service."""
import argparse
import json
import os
from pathlib import Path
import signal
import time

parser = argparse.ArgumentParser()
parser.add_argument('--pid', type=int, required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--stop', type=Path, required=True)
parser.add_argument('--trace-after-browser', type=Path)
parser.add_argument('--trace-above', type=int, default=0)
args = parser.parse_args()
if bool(args.trace_after_browser) != bool(args.trace_above) or args.trace_above < 0:
    raise SystemExit('A synthetic browser phase file and positive trace threshold must be provided together.')
lines = Path(f'/proc/{args.pid}/cgroup').read_text().splitlines()
paths = [line.split(':', 2)[2] for line in lines if line.startswith('0::')]
if len(paths) != 1:
    raise SystemExit('The synthetic service must use one cgroup v2 path.')
cgroup = Path('/sys/fs/cgroup') / paths[0].lstrip('/')
if (cgroup / 'memory.max').read_text().strip() != '536870912':
    raise SystemExit('The expected 512 MiB cgroup was not enforced.')
keys = ('anon', 'file', 'kernel', 'file_dirty', 'file_writeback', 'inactive_file', 'active_file', 'slab')
traced = False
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
            if (args.trace_after_browser and not traced and record['current'] >= args.trace_above
                    and args.trace_after_browser.is_file()
                    and 'primary_browser_closed' in args.trace_after_browser.read_text()):
                os.kill(args.pid, signal.SIGUSR1)
                traced = True
                output.write(json.dumps({'time': time.time(), 'trace_requested': True}) + '\n')
                output.flush()
        except (FileNotFoundError, ProcessLookupError):
            break
        time.sleep(0.05 if args.trace_after_browser else 0.2)
