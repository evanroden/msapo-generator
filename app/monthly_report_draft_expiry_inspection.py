"""Read-only inspection of one expressly authorized browser recovery journal.

This is an unwired internal seam, not a cleanup or permission system. A browser
cookie is not authentication. The future caller must supply a trusted current
access authorizer, which is checked before and after the read. No scheduler or
application route imports this module. Every result is protected: this store
has no proved editor-inactivity or reference-inventory authority, so an old
content-save timestamp never authorizes deletion.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
import stat
import zlib

from app import monthly_report_active_work as active, monthly_report_library as library
from app.monthly_report_model import ReportPeriod


@dataclass(frozen=True)
class Inspection:
    """A bounded observation, not authority to discard a draft or its assets."""
    status: str
    age_at_least_30_days: bool | None = None
    revision: int | None = None
    generation: str = ''
    journal_sha256: str = ''
    protected_reasons: tuple[str, ...] = ()


def _authorize(authorizer, context, scope):
    """No default authorizer; the caller must supply its trusted access gate."""
    if context is None or not callable(authorizer):
        raise PermissionError('Current report access is required.')
    try:
        owner = authorizer(context, scope)
    except Exception as exc:
        raise PermissionError('Current report access could not be verified.') from exc
    if not isinstance(owner, str) or not owner or len(owner) > 256:
        raise PermissionError('Current report access could not be verified.')
    return owner


class _NamespaceUnavailable(OSError):
    """The storage root or an intermediate directory cannot be established."""


def _read_bounded(root, parts):
    """Open beneath the selected root without following any path symlink.

    Never create a directory or lock file. A second whole read by the caller
    detects an intervening replacement; it is an observation, not a lock or a
    guarantee that the journal will remain unchanged after returning.
    """
    if not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
        raise OSError('No safe no-follow reader is available.')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        directory = os.open(root, flags)
    except FileNotFoundError as exc:
        raise _NamespaceUnavailable('Journal root is unavailable.') from exc
    try:
        for part in parts[:-1]:
            if not part or part in ('.', '..') or '/' in part or '\\' in part:
                raise OSError('Invalid journal path.')
            try:
                next_directory = os.open(part, flags, dir_fd=directory)
            except FileNotFoundError as exc:
                raise _NamespaceUnavailable('Journal namespace is unavailable.') from exc
            os.close(directory)
            directory = next_directory
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_size > library.MAX_JSON_BYTES:
                raise OSError('Invalid journal file.')
            with os.fdopen(descriptor, 'rb', closefd=False) as source:
                raw = source.read(library.MAX_JSON_BYTES + 1)
            after = os.fstat(descriptor)
            if len(raw) > library.MAX_JSON_BYTES or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise OSError('Journal changed while reading.')
            current = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
                    current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
                raise OSError('Journal changed while reading.')
            return raw
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)


def _decode_complete_json(raw):
    """Bound decoded bytes and reject incomplete or concatenated gzip data."""
    if raw[:2] != b'\x1f\x8b':
        if len(raw) > library.MAX_JSON_DECOMPRESSED_BYTES:
            raise ValueError('Journal exceeds its decoded size limit.')
        return library._decode_stored_json(raw)
    try:
        inflater = zlib.decompressobj(31)
        decoded = inflater.decompress(raw, library.MAX_JSON_DECOMPRESSED_BYTES + 1)
    except zlib.error as exc:
        raise ValueError('Compressed journal is invalid.') from exc
    if (len(decoded) > library.MAX_JSON_DECOMPRESSED_BYTES or not inflater.eof
            or inflater.unconsumed_tail or inflater.unused_data):
        raise ValueError('Compressed journal is incomplete or invalid.')
    return json.loads(decoded)


def inspect_one(*, token, contract, profile_key, period, now, context=None, authorizer=None):
    """Inspect one exact scope; never enumerate, save, discard or authorize expiry.

    The authorizer receives the authenticated context and (contract, profile,
    month, hashed browser identity). It must independently authorize that exact
    scope, including the profile's actual sites, and return a stable authenticated-
    owner identifier; it must not use the browser token as proof of access.
    A caller-provided callback by itself is not an authentication authority.
    No production authorizer or publicly callable route exists here.
    The caller must arrange a trusted, authenticated integration separately.
    """
    if not active.enabled(token) or not isinstance(period, ReportPeriod):
        raise ValueError('A valid browser and report period are required.')
    # Validate path components before authorization, without opening anything.
    root = library._root()
    folder = active._directory(token, contract, profile_key, period)
    parts = (*folder.relative_to(root).parts, 'working.json')
    scope = (contract, profile_key, period.key, sha256(token.encode('ascii')).hexdigest())
    owner = _authorize(authorizer, context, scope)
    def finish(result):
        # Decoding can take time. Recheck both authority and the observation
        # after decoding, without creating a lock or granting cleanup rights.
        if _authorize(authorizer, context, scope) != owner:
            raise PermissionError('Report access changed during inspection.')
        try:
            final = _read_bounded(root, parts)
        except FileNotFoundError:
            final = None
        except (OSError, NotImplementedError, TypeError):
            final = False
        if _authorize(authorizer, context, scope) != owner:
            raise PermissionError('Report access changed during inspection.')
        if final != second:
            return Inspection('changed', protected_reasons=('journal_changed_during_inspection',))
        return result
    try:
        first = _read_bounded(root, parts)
    except FileNotFoundError:
        first = None
    except (OSError, NotImplementedError, TypeError):
        first = False
    if _authorize(authorizer, context, scope) != owner:
        raise PermissionError('Report access changed during inspection.')
    try:
        second = _read_bounded(root, parts)
    except FileNotFoundError:
        second = None
    except (OSError, NotImplementedError, TypeError):
        second = False
    if _authorize(authorizer, context, scope) != owner:
        raise PermissionError('Report access changed during inspection.')
    if first is False or second is False:
        return finish(Inspection('unreadable', protected_reasons=('journal_unverified',)))
    if first != second:
        return finish(Inspection('changed', protected_reasons=('journal_changed_during_inspection',)))
    if first is None:
        return finish(Inspection('missing', protected_reasons=('no_journal',)))
    try:
        value = _decode_complete_json(first)
        if (not isinstance(value, dict) or type(value.get('schema')) is not int
                or value['schema'] != 1):
            raise ValueError('Unknown journal schema.')
        if value.get('kind') == 'browser_active_work_discarded_v1':
            if (type(value.get('revision')) is not int or value['revision'] < 1
                    or not active.enabled(active._generation(value))):
                raise ValueError('Invalid discard tombstone.')
            return finish(Inspection('discarded', protected_reasons=('no_active_journal',)))
        if (value.get('kind') != 'browser_active_work_v1'
                or type(value.get('revision')) is not int or value['revision'] < 1
                or type(value.get('base_snapshot_revision')) is not int or value['base_snapshot_revision'] < 0):
            raise ValueError('Unknown journal classification.')
        draft = active._verified_saved_draft(value)
        if (draft.profile.contract, draft.profile.key, draft.period) != (contract, profile_key, period):
            raise ValueError('Journal scope changed.')
        active._journal_assets(value)
        generation = active._generation(value)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return finish(Inspection('unreadable', protected_reasons=('journal_unverified',)))
    reasons = ['editor_activity_unverified', 'references_unverified', 'cleanup_not_enabled']
    if not generation:
        reasons.append('legacy_generation_unverified')
    age = None
    try:
        changed = datetime.fromisoformat(value.get('updated_at', ''))
        if (not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None
                or changed.tzinfo is None or changed.utcoffset() is None or changed > now):
            raise ValueError('Invalid clock.')
        # Inclusive 30-day age is a diagnostic threshold, not an inactivity proof.
        age = now - changed >= timedelta(days=30)
    except (TypeError, ValueError, OverflowError):
        reasons.append('timestamp_unverified')
    return finish(Inspection('protected', age, value['revision'], generation,
                             sha256(first).hexdigest(), tuple(reasons)))
