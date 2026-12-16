"""Read-only host/design receipts for a currently authorized saved version.

This is a backend seam, not an authentication system or public endpoint. The
caller must supply a server-side verifier of the current request on each call.
No fallback prepares, installs, rebinds, or writes a master/design.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import os
import re
import shutil
import subprocess

from app import monthly_report_designs as designs, monthly_report_library as library
from app.public_build import runtime_commit


@dataclass(frozen=True)
class ReceiptRequest:
    contract: str
    profile_key: str
    sites: tuple[str, ...]
    period: str
    revision: int


def _hash_file(path):
    with Path(path).open('rb') as stream:
        return __import__('hashlib').file_digest(stream, 'sha256').hexdigest()


def _version(command, *arguments):
    binary = shutil.which(command)
    if not binary:
        return None
    try:
        result = subprocess.run((binary, *arguments), capture_output=True, text=True,
                                timeout=5, check=False)
        value = (result.stdout or result.stderr).strip().splitlines()
        return value[0][:200] if result.returncode == 0 and value else None
    except (OSError, subprocess.SubprocessError):
        return None


def _font_fingerprint():
    """Hash actual installed font bytes, or say unavailable within a budget."""
    binary = shutil.which('fc-list')
    if not binary:
        return None
    try:
        result = subprocess.run((binary, '--format=%{file}\\n'), capture_output=True,
                                text=True, timeout=5, check=False)
        if result.returncode or len(result.stdout) > 1024 * 1024:
            return None
        paths = sorted({Path(name).resolve() for name in result.stdout.splitlines() if name})
        if not paths or len(paths) > 2048 or sum(path.stat().st_size for path in paths) > 512 * 1024 * 1024:
            return None
        digests = sorted(_hash_file(path) for path in paths)
        return sha256('\\n'.join(digests).encode('ascii')).hexdigest()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _runtime(environ):
    azure = bool(environ.get('CONTAINER_APP_NAME'))
    render = bool(environ.get('RENDER_SERVICE_ID'))
    role = 'azure' if azure and not render else 'render' if render and not azure else 'unknown'
    image = environ.get('APP_IMAGE_DIGEST', '')
    image = image.lower() if re.fullmatch(r'sha256:[0-9a-fA-F]{64}', image) else None
    return {'host_role': role, 'commit': runtime_commit(environ) or None, 'image_digest': image,
            'pdf_engine': __import__('pymupdf').VersionBind,
            'word_converter': _version('libreoffice', '--version') or _version('soffice', '--version'),
            'fontconfig': _version('fc-match', '--version'), 'font_files_sha256': _font_fingerprint()}


def _design(profile):
    """Read only the exact pinned original and previously prepared copy."""
    from app.monthly_report_docx import SHELL_PATH
    pin = None
    try:
        pin = designs.fingerprint(profile)
        original = designs.source_for(profile)
        if original is None:
            return {'kind': 'generic_shell', 'pin': pin or None, 'status': 'generic_fallback',
                    'original_sha256': _hash_file(SHELL_PATH), 'working_sha256': None,
                    'compatibility_transformations': None, 'master_versions': ()}
        original_hash = _hash_file(original)
        if not designs.is_master(profile):
            return {'kind': 'contract_design', 'pin': pin, 'status': 'verified',
                    'original_sha256': original_hash, 'working_sha256': original_hash,
                    'compatibility_transformations': (), 'master_versions': ()}
        metadata = designs._metadata(profile, pin)
        expected_original = metadata.get('source_sha256') if 'companion_sha256' in metadata else pin
        if original_hash != expected_original:
            raise ValueError('The pinned master changed while reading.')
        history = designs.master_state().get('history', ())
        versions = []
        for index, entry in enumerate(history, 1):
            if not isinstance(entry, dict) or entry.get('hash') != pin:
                continue
            path = library._root() / 'designs' / 'master' / 'history' / f'{index:08d}.json'
            if path.exists():
                record = library._read(path)
                if record.get('revision') == index and record.get('default') == pin:
                    versions.append(index)
        versions = tuple(versions)
        result = {'kind': 'company_master', 'pin': pin, 'status': 'working_copy_unavailable',
                  'original_sha256': original_hash, 'working_sha256': None,
                  'compatibility_transformations': None, 'master_versions': versions}
        # Absence of a recorded preparation result is not proof the original
        # and an installed compatibility working copy were equivalent.
        transforms = metadata.get('compatibility_transformations')
        if ('working_sha256' not in metadata or not isinstance(transforms, list)
                or any(not isinstance(value, str) for value in transforms)):
            return result
        working = designs.render_source_for(profile)
        working_hash = _hash_file(working)
        expected = metadata['working_sha256'] or original_hash
        if (working_hash != expected or bool(metadata['working_sha256']) != bool(transforms)):
            return result
        return {**result, 'status': 'verified', 'working_sha256': working_hash,
                'compatibility_transformations': tuple(transforms)}
    except (ValueError, OSError, TypeError):
        return {'kind': 'company_master' if designs.is_master(profile) else 'contract_design',
                'pin': pin or None, 'status': 'working_copy_unavailable',
                'original_sha256': None, 'working_sha256': None,
                'compatibility_transformations': None, 'master_versions': ()}


def saved_version_receipt(context, contract, profile_key, period, revision, sites, *, authorize,
                          environ=None):
    """Read a scoped immutable revision and recheck access and identity after it."""
    if (not isinstance(sites, tuple) or not sites or len(set(sites)) != len(sites)
            or any(not isinstance(site, str) or not site for site in sites)):
        raise ValueError('Choose the exact report sites for this receipt.')
    request = ReceiptRequest(contract, profile_key, tuple(sorted(sites)), period.key, revision)
    if not callable(authorize) or authorize(context, request) is not True:
        raise PermissionError('Current report access is required for this receipt.')
    saved = library.load_snapshot_version(contract, profile_key, period, revision)
    actual_sites = tuple(sorted(site.key for site in saved.draft.profile.facilities))
    if actual_sites != request.sites:
        raise PermissionError('The selected saved report has a different site scope.')
    design = _design(saved.draft.profile)
    runtime = _runtime(os.environ if environ is None else environ)
    if authorize(context, request) is not True:
        raise PermissionError('Report access changed while the receipt was prepared.')
    if _design(saved.draft.profile) != design:
        raise ValueError('The pinned design changed while the receipt was prepared.')
    if library.load_snapshot_version(contract, profile_key, period, revision) != saved:
        raise ValueError('The saved report changed while the receipt was prepared.')
    scope = sha256(repr((contract, profile_key, request.sites, period.key)).encode('utf-8')).hexdigest()
    return {'scope_sha256': scope, 'period': period.key, 'revision': revision,
            'draft_fingerprint': saved.draft.fingerprint, 'design': design, 'runtime': runtime}


def matching_design_runtime(first, second):
    """Necessary identity checks, never a claim of rendered-artifact parity."""
    try:
        design_a, design_b = first['design'], second['design']
        runtime_a, runtime_b = first['runtime'], second['runtime']
        return (first['scope_sha256'] == second['scope_sha256']
                and first['draft_fingerprint'] == second['draft_fingerprint']
                and design_a['status'] == design_b['status'] == 'verified'
                and bool(design_a['pin']) and design_a['pin'] == design_b['pin']
                and design_a['compatibility_transformations'] == design_b['compatibility_transformations']
                and bool(design_a['original_sha256'])
                and design_a['original_sha256'] == design_b['original_sha256']
                and bool(design_a['working_sha256'])
                and design_a['working_sha256'] == design_b['working_sha256']
                and all(runtime_a.get(key) and runtime_a.get(key) == runtime_b.get(key)
                        for key in ('commit', 'image_digest', 'pdf_engine', 'word_converter', 'fontconfig', 'font_files_sha256')))
    except (KeyError, TypeError):
        return False
