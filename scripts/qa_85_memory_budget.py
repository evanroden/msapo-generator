"""Require a 64 MiB reserve in the capped synthetic Starting Report run."""
from pathlib import Path
import argparse

parser = argparse.ArgumentParser()
parser.add_argument('peak_file', type=Path)
args = parser.parse_args()
peak = int(args.peak_file.read_text().strip())
limit = 448 * 1024 * 1024
if peak > limit:
    raise AssertionError(f'Cgroup peak {peak} bytes exceeds the {limit}-byte reserve limit.')
print(f'Cgroup peak {peak} bytes retained at least 64 MiB of the 512 MiB limit.')
