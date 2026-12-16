"""One private job's immutable, scope-bound starting-report evidence."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat


def _scope(draft):
    return (draft.profile.contract, draft.profile.key, draft.period.key,
            tuple(sorted(site.key for site in draft.profile.facilities)),
            draft.profile.template, draft.profile.imported_from)


def _native_identity(source):
    from app.monthly_report_private_build import _native_evidence
    return sha256(json.dumps(_native_evidence(source), ensure_ascii=False,
                             separators=(',', ':')).encode()).hexdigest()


def _copy_checked(path, expected, destination=None):
    from app.monthly_report_import import MAX_DOCX_BYTES

    if path.is_symlink():
        raise ValueError('The private starting report is unavailable. Select it again.')
    digest, size = sha256(), 0
    output = None
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(path, flags), 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_DOCX_BYTES:
                raise ValueError('The private starting report is unavailable or exceeds its reading limit.')
            if destination is not None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                output = os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOCX_BYTES:
                    raise ValueError('The private starting report changed during reading.')
                digest.update(chunk)
                if output is not None:
                    output.write(chunk)
            after = os.fstat(source.fileno())
        if (size != before.st_size or before.st_size != after.st_size or
                before.st_mtime_ns != after.st_mtime_ns or digest.hexdigest() != expected):
            raise ValueError('The private starting report changed. Review the current original again.')
    except OSError as exc:
        raise ValueError('The private starting report is unavailable. Select it again.') from exc
    finally:
        if output is not None:
            output.close()


@dataclass(frozen=True)
class StartingReference:
    path: Path
    source_id: str
    native_identity: str
    scope: tuple

    def _verify_identity(self, draft):
        if _scope(draft) != self.scope:
            raise ValueError('The private report sites, month or design changed. Review the starting report again.')
        matches = [source for source in draft.sources if source.id == self.source_id]
        if (len(matches) != 1 or matches[0].sha256 != self.source_id or matches[0].suffix != '.docx'
                or _native_identity(matches[0]) != self.native_identity):
            raise ValueError('The private starting-report evidence changed. Review the original again.')

    def verify(self, draft):
        self._verify_identity(draft)
        _copy_checked(self.path, self.source_id)

    def stage(self, root, relative_project, draft):
        self._verify_identity(draft)
        destination = Path(root) / relative_project / 'imports' / (self.source_id + '.docx')
        _copy_checked(self.path, self.source_id, destination)
        self._verify_identity(draft)


def starting_reference(path, draft, digest):
    """Bind only a candidate source already created by the reviewed mapper."""
    matches = [source for source in draft.sources if source.id == digest]
    if not matches:
        return None
    if len(matches) != 1 or not any(item.source_item_ref.startswith('docx:' + digest + ':')
                                    for item in draft.follow_ups):
        raise ValueError('The private starting-report evidence has no matching reviewed candidate.')
    reference = StartingReference(Path(path), digest, _native_identity(matches[0]), _scope(draft))
    reference.verify(draft)
    return reference
