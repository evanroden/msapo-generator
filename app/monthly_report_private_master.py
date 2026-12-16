"""Freeze an already installed master for one disposable private build.

Only an explicit master pin with an existing, verified preparation receipt is
accepted. No normalization, installation, shared-state write, or fallback is
performed here. The caller must have finished its ordinary report access and
review checks before invoking this scoped read.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path

from app import monthly_report_designs as designs, monthly_report_library as library


def _digest_file(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('The pinned master file is unavailable; no private output was created.')
    digest = sha256()
    count = 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            count += len(chunk)
            if count > limit:
                raise ValueError('The pinned master exceeds its safe reading limit.')
            digest.update(chunk)
    if not count:
        raise ValueError('The pinned master file is empty.')
    return digest.hexdigest()


@dataclass(frozen=True)
class _File:
    source: Path
    destination: str
    digest: str
    limit: int


def _stage_files(files, private_root):
    private_root = Path(private_root).resolve()
    for item in files:
        target = private_root / item.destination
        if not target.resolve().is_relative_to(private_root):
            raise ValueError('The private input destination is invalid.')
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = sha256()
        size = 0
        with item.source.open('rb') as source, os.fdopen(
                os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as destination:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > item.limit:
                    raise ValueError('A private input changed while staging.')
                digest.update(chunk)
                destination.write(chunk)
        if not size or digest.hexdigest() != item.digest:
            raise ValueError('A private input changed while staging.')


@dataclass(frozen=True)
class FrozenMaster:
    profile: object
    root: Path
    files: tuple[_File, ...]
    original_sha256: str
    working_sha256: str
    transformations: tuple[str, ...]
    identity: str

    def verify_current(self):
        """Recheck the same immutable files after the private context closes."""
        if library._root().resolve() != self.root:
            raise ValueError('The report storage scope changed; no private output was created.')
        for item in self.files:
            if _digest_file(item.source, item.limit) != item.digest:
                raise ValueError('The pinned master changed; review the private copy again.')
        from app.monthly_report_environment_receipt import _design
        current = _design(self.profile)
        if (current['status'] != 'verified' or current['pin'] != designs.fingerprint(self.profile)
                or current['original_sha256'] != self.original_sha256
                or current['working_sha256'] != self.working_sha256
                or current['compatibility_transformations'] != self.transformations):
            raise ValueError('The pinned master preparation changed; review the private copy again.')

    def stage(self, private_root):
        """Copy only the frozen files into the new, still-unbound scratch root."""
        self.verify_current()
        _stage_files(self.files, private_root)
        self.verify_current()


def freeze_master(profile):
    """Capture the exact installed original, prepared copy and metadata."""
    if not designs.is_master(profile):
        raise ValueError('Choose an explicitly pinned installed master for this private copy.')
    from app.monthly_report_environment_receipt import _design
    from app.monthly_report_import import MAX_DOCX_BYTES
    from app.monthly_report_render_profile import MAX_PDF_BYTES

    root = library._root().resolve()
    info = _design(profile)
    if info['status'] != 'verified':
        raise ValueError('The installed master working copy or its preparation receipt is unavailable. '
                         'Restore that exact master before creating a private copy.')
    pin = designs.fingerprint(profile)
    master = root / 'designs' / 'master'
    original = designs.source_for(profile)
    working = designs.render_source_for(profile)
    metadata_path = master / 'metadata' / (pin + '.json')
    metadata, metadata_raw = library._read_with_bytes(metadata_path)
    # _metadata independently checks any companion PDF and its paired identity.
    if designs._metadata(profile, pin) != metadata:
        raise ValueError('The pinned master metadata changed while reading it.')
    original_hash, working_hash = info['original_sha256'], info['working_sha256']
    candidates = [(original, 'designs/master/' + original_hash + '.docx', original_hash, MAX_DOCX_BYTES),
                  (metadata_path, 'designs/master/metadata/' + pin + '.json',
                   sha256(metadata_raw).hexdigest(), library.MAX_JSON_BYTES)]
    if working != original:
        candidates.append((working, 'designs/master/working/' + working_hash + '.docx',
                           working_hash, MAX_DOCX_BYTES))
    if companion := metadata.get('companion_sha256'):
        candidates.append((master / (companion + '.pdf'), 'designs/master/' + companion + '.pdf',
                           companion, MAX_PDF_BYTES))
    files = []
    for path, destination, expected, limit in candidates:
        path = Path(path)
        if not path.resolve().is_relative_to(master.resolve()) or _digest_file(path, limit) != expected:
            raise ValueError('The pinned master failed its integrity check.')
        files.append(_File(path, destination, expected, limit))
    values = (pin, original_hash, working_hash, tuple(info['compatibility_transformations']),
              tuple((item.destination, item.digest) for item in files))
    identity = sha256(json.dumps(values, separators=(',', ':')).encode('utf-8')).hexdigest()
    snapshot = FrozenMaster(profile, root, tuple(files), original_hash, working_hash,
                            tuple(info['compatibility_transformations']), identity)
    snapshot.verify_current()
    return snapshot
