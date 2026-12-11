"""Run as an authorized operator on the active service, never during deploy."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app import monthly_report_designs as designs, monthly_report_library as library
from app.monthly_report_master_successor import PARENT, SUCCESSOR, install_verified_successor
from app.monthly_report_master_successor_build import build_successor


def _mounted(path):
    """Render persistent data mount must exist in this running Linux instance."""
    if not path.is_dir() or not path.is_absolute():
        return False
    return any(len(fields) > 4 and fields[4] == str(path) for fields in
               (line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines()))


def _installed(digest):
    return designs.source_for(SimpleNamespace(contract='', template=designs.MASTER_PREFIX + digest))


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'prepare', 'activate', 'restore'))
    parser.add_argument('--expected-revision', type=int)
    parser.add_argument('--previous-revision', type=int)
    parser.add_argument('--actor')
    args = parser.parse_args(argv)
    data = Path(os.environ.get('EPC_DATA_DIR', '')).resolve()
    if (not os.environ.get('EPC_DATA_DIR') or not _mounted(data)
            or library._root().resolve() != data / 'monthly_reports'):
        raise ValueError('The active report store is not on the configured persistent mount. No change was made.')
    current = designs.master_state()
    digest = current['default']
    if digest not in (PARENT, SUCCESSOR):
        raise ValueError('The active report store does not have a verified AR rollout master. No change was made.')
    _installed(digest)  # Read-only file integrity check even on status.
    details = {'persistent_store': str(data), 'revision': current['revision'], 'master_sha256': digest}
    if args.action == 'status':
        print(json.dumps(details, sort_keys=True))
        return
    if args.action == 'prepare':
        if digest != PARENT:
            raise ValueError('The verified predecessor must be active to prepare the successor.')
        with TemporaryDirectory(prefix='enfra-ar-master-') as directory:
            build_successor(_installed(PARENT), Path(directory) / 'verified.docx')
        print(json.dumps({**details, 'candidate_verified': True, 'candidate_sha256': SUCCESSOR}, sort_keys=True))
        return
    if args.expected_revision != current['revision'] or not args.actor or not args.actor.strip():
        raise ValueError('Rerun status and supply the exact current revision and the acting operator name. No change was made.')
    if args.action == 'activate':
        if digest != PARENT:
            raise ValueError('The verified predecessor must be active for the rollout.')
        with TemporaryDirectory(prefix='enfra-ar-master-') as directory:
            source = build_successor(_installed(PARENT), Path(directory) / 'verified.docx')
            revision = install_verified_successor(source, actor=args.actor, expected_revision=args.expected_revision)
        result = SUCCESSOR
    else:
        if args.previous_revision is None:
            raise ValueError('Specify the verified historical predecessor revision.')
        revision = designs.reactivate_ar_parent(args.previous_revision, actor=args.actor,
                                                expected_revision=args.expected_revision)
        result = PARENT
    print(json.dumps({'revision': revision, 'master_sha256': result, 'saved_report_pins_changed': False}, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
