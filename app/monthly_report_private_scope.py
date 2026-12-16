"""Freeze the existing contract-site evidence for one private operation."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from app import monthly_report_library as library
from app.monthly_report_private_master import _File, _digest_file, _stage_files


def draft_directory_references(draft):
    references = [reference for block in draft.blocks for reference in block.references]
    references += [table.reference for block in draft.blocks for table in block.extra_tables]
    references += [reference for item in draft.follow_ups for reference in item.references]
    return tuple(sorted(set(reference for reference in references if isinstance(reference, str)
                            and re.fullmatch(r'directory:[^:]+:[1-9][0-9]{0,9}', reference))))


@dataclass(frozen=True)
class FrozenScope:
    profile: object
    root: Path
    references: tuple[str, ...]
    facilities: tuple
    files: tuple[_File, ...]
    identity: str
    catalog_identity: str
    has_external_evidence: bool

    def verify_current(self):
        if library._root().resolve() != self.root:
            raise ValueError('The report storage scope changed; no private output was created.')
        if _capture(self.profile, self.references).identity != self.identity:
            raise ValueError('The contract site evidence changed; review the private copy again.')

    def stage(self, private_root):
        self.verify_current()
        _stage_files(self.files, private_root)
        self.verify_current()


def _capture(profile, references):
    from app import monthly_report_directory as directory
    from app.monthly_report_capacity import contract_facilities

    root = library._root().resolve()
    facilities = contract_facilities(profile)
    direct = directory._path(profile.contract)
    current = directory.load_directory(profile.contract)
    paths = {direct}
    if current is not None:
        paths.add(directory._path(current.contract))
    # Existing directory resolution checks ambiguous or damaged identities.
    if len(references) > 100:
        raise ValueError('The contract site evidence exceeds the private review limit.')
    needed = {}
    for reference in references:
        _, contract_key, revision = reference.split(':')
        needed.setdefault(contract_key, set()).add(int(revision))
    files = []
    for directory_path in sorted(paths):
        entries = [directory_path / 'manifest.json']
        entries.extend(directory_path / 'history' / f'{revision:08d}.json'
                       for revision in sorted(needed.get(directory_path.name, ())))
        for path in entries:
            if not path.exists():
                continue  # Existing validation reports a missing historical receipt.
            if not path.resolve().is_relative_to(root):
                raise ValueError('Contract site evidence is outside its storage scope.')
            # Validate the exact stored schema and bounds before staging.
            library._read(path)
            files.append(_File(path, str(path.relative_to(root)),
                               _digest_file(path, library.MAX_JSON_BYTES), library.MAX_JSON_BYTES))
    values = (profile.contract, profile.key,
              tuple(asdict(site) for site in profile.facilities),
              tuple(asdict(site) for site in facilities), references,
              tuple((item.destination, item.digest) for item in files))
    identity = sha256(json.dumps(values, sort_keys=True, separators=(',', ':'),
                                 ensure_ascii=False).encode()).hexdigest()
    catalog = (profile.contract, profile.key, tuple(asdict(site) for site in profile.facilities),
               tuple(asdict(site) for site in facilities),
               tuple((item.destination, item.digest) for item in files
                     if item.destination.endswith('/manifest.json')))
    catalog_identity = sha256(json.dumps(catalog, sort_keys=True, separators=(',', ':'),
                                         ensure_ascii=False).encode()).hexdigest()
    # A non-selected facility may come from another saved profile even when
    # no directory exists. That catalog needs a distinct review identity too.
    external = bool(files) or tuple(facilities) != tuple(profile.facilities)
    return FrozenScope(profile, root, references, facilities, tuple(files), identity, catalog_identity, external)


def freeze_scope(profile, references=()):
    return _capture(profile, tuple(references))
