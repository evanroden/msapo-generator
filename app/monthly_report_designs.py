"""Versioned, contract-scoped native Word page designs.

Reference reports remain runtime data, never source-controlled templates. A
draft pins the selected file hash; installing another reference cannot change
the appearance of an already pinned report.
"""

from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
import re

from app import monthly_report_library as library

PREFIX = "enfra_native:"
MASTER_PREFIX = "enfra_master:"
BUILTIN_PREFIX = "enfra_builtin:"


def _directory(contract):
    return library._root() / "designs" / library._contract_directory(contract)


def state(contract):
    path = _directory(contract) / "manifest.json"
    return library._read(path) if path.exists() else {"revision": 0, "default": "", "profiles": {}, "history": []}


def master_state():
    path = library._root() / "designs" / "master" / "manifest.json"
    current = library._read(path) if path.exists() else {"revision": 0, "default": "", "history": []}
    revision = current.get("revision")
    default = current.get("default")
    if type(revision) is not int or revision < 0:
        raise library.LibraryError("The company master revision is invalid; existing data was preserved.")
    if not isinstance(default, str) or (default and not re.fullmatch(r"[0-9a-f]{64}", default)):
        raise library.LibraryError("The company master reference is invalid; existing data was preserved.")
    return current


def _digest(profile):
    if profile.template.startswith(BUILTIN_PREFIX):
        return ""
    prefix = MASTER_PREFIX if profile.template.startswith(MASTER_PREFIX) else PREFIX
    if profile.template.startswith(prefix):
        value = profile.template[len(prefix):]
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("The saved report design reference is invalid.")
        return value
    saved = state(profile.contract)
    selected = saved.get("profiles", {}).get(profile.key)
    if selected:
        return selected
    # Older saved drafts predate explicit design pins. Their imported original
    # is still their design; installing the company master must not replace it.
    # Keep the reference even if its file is missing so source_for fails clearly.
    if profile.imported_from:
        return profile.imported_from
    # Selecting a company default belongs to pin(), never asset resolution:
    # installing the first master must not re-style a saved generic snapshot.
    return saved.get("default", "")


def is_master(profile):
    """Only an explicit company-master pin selects shared master assets."""
    return profile.template.startswith(MASTER_PREFIX)


def _metadata(profile, digest):
    directory = library._root() / "designs" / "master" if is_master(profile) else _directory(profile.contract)
    path = directory / "metadata" / (digest + ".json")
    if not path.exists():
        return {}
    value = library._read(path)
    if "companion_sha256" in value:
        from app.monthly_report_render_profile import identity
        if any(not isinstance(value.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", value[key]) for key in ("source_sha256", "companion_sha256")):
            raise ValueError("The saved PDF rendering profile failed its integrity check.")
        if identity(value.get("source_sha256", ""), value["companion_sha256"], value.get("render_profile")) != digest:
            raise ValueError("The saved PDF rendering profile failed its integrity check.")
        companion = directory / (value["companion_sha256"] + ".pdf")
        if not companion.is_file():
            raise ValueError("The saved companion PDF failed its integrity check.")
        with companion.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != value["companion_sha256"]:
                raise ValueError("The saved companion PDF failed its integrity check.")
    return value


def render_profile_for(profile):
    from app.monthly_report_render_profile import validate_profile
    digest = _digest(profile)
    metadata = _metadata(profile, digest) if digest else {}
    return validate_profile(metadata.get("render_profile") if "companion_sha256" in metadata else None)


def _paired_metadata(source, source_hash, companion_pdf):
    if companion_pdf is None:
        return source_hash, {}
    from app.monthly_report_render_profile import MAX_PDF_BYTES, calibrate, identity
    companion_pdf = Path(companion_pdf)
    if not 0 < companion_pdf.stat().st_size <= MAX_PDF_BYTES:
        raise ValueError("The companion PDF must be nonempty and at most 30 MB.")
    with companion_pdf.open("rb") as stream:
        pdf_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    evidence = calibrate(source, companion_pdf)
    with companion_pdf.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != pdf_hash:
            raise ValueError("The companion PDF changed during inspection. Choose it again.")
    digest = identity(source_hash, pdf_hash, evidence["render_profile"])
    return digest, {"source_sha256": source_hash, "companion_sha256": pdf_hash, **evidence}


def source_for(profile):
    digest = _digest(profile)
    if not digest:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("The saved report design reference is invalid.")
    metadata = _metadata(profile, digest)
    source_hash = metadata["source_sha256"] if "companion_sha256" in metadata else digest
    if is_master(profile):
        # A company master has no contract directory. Resolve only its exact,
        # integrity-checked pinned global original.
        candidates = [library._root() / "designs" / "master" / (source_hash + ".docx")]
    else:
        directory = _directory(profile.contract)
        candidates = [directory / (source_hash + ".docx"),
                      library._profile_path(profile.contract, profile.key) / "imports" / (source_hash + ".docx")]
        # A new site can reuse a pinned design within its own contract.
        # Never search another contract or choose an import by recency.
        candidates.extend((library._root() / "library" / library._contract_directory(profile.contract)).glob("*/imports/" + source_hash + ".docx"))
    for path in candidates:
        if path.is_file():
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != source_hash:
                raise ValueError("The saved ENFRA design failed its integrity check.")
            return path
    raise ValueError("The original ENFRA page design is unavailable. Restore its saved reference report in Report design settings.")


def render_source_for(profile):
    """Resolve an immutable render-safe master working copy, preserving the original pin."""
    original = source_for(profile)
    if original is None or not is_master(profile):
        return original
    digest = _digest(profile)
    metadata = _metadata(profile, digest)
    working_hash = metadata.get("working_sha256")
    if not working_hash:
        return original  # Legacy installed masters keep their exact old semantics.
    if not isinstance(working_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", working_hash):
        raise ValueError("The installed master compatibility reference is invalid.")
    working = library._root() / "designs" / "master" / "working" / (working_hash + ".docx")
    if not working.is_file():
        raise ValueError("The installed master working copy is missing; restore this version in Report design settings.")
    with working.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != working_hash:
            raise ValueError("The installed master working copy failed its integrity check.")
    return working


@dataclass(frozen=True)
class UsedDesign:
    """The page design that finished files were made with, and the exact files behind it."""
    name: str
    files: tuple[tuple[str, str], ...] = ()  # (what it is, its SHA-256)


def used_design(profile, *, view=None, artwork=""):
    """Record the pinned design, never the one that is current today.

    The render has already checked these files against their recorded hashes.
    A damaged master list only costs the version number, as it never stops an
    older report from printing in its own design.
    """
    digest = _digest(profile)
    if not digest:
        return UsedDesign("Built-in report design")
    metadata = _metadata(profile, digest)
    name = "Report-specific design"
    if is_master(profile):
        name = "ENFRA master"
        try:
            installed = master_state()
        except (ValueError, OSError):
            installed = {}
        history = installed.get("history")
        if isinstance(history, list) and len(history) == installed["revision"]:
            versions = [number for number, entry in enumerate(history, 1)
                        if isinstance(entry, dict) and entry.get("hash") == digest]
            name += "".join(f", version {number}" for number in versions[-1:])
    return UsedDesign(name, tuple((label, value) for label, value in (
        ("Design's original Word file", metadata["source_sha256"] if "companion_sha256" in metadata else digest),
        ("Design's prepared copy", view.rendition_inspection.sha256 if view else metadata.get("working_sha256")),
        ("Design's matching PDF", metadata.get("companion_sha256")),
        ("Design's review receipt", view.receipt_sha256 if view else ""),
        ("Design's reviewed artwork", artwork),
    ) if value))


def installed_master_download(revision=None):
    """Return the selected installed Word original without changing stored state.

    Omission selects the current manifest snapshot. An explicit older revision
    must agree with both the recorded history and its immutable installation
    record; an unavailable version never falls back to the current master.
    The revision and hash travel with the verified bytes.
    """
    from types import SimpleNamespace
    from app.monthly_report_import import MAX_DOCX_BYTES

    current = master_state()
    latest = current["revision"]
    digest = current["default"]
    if revision is None:
        revision = latest
    elif type(revision) is not int or not 0 < revision <= latest:
        raise ValueError("The selected master version is unavailable.")
    elif revision != latest:
        history = current.get("history")
        if not isinstance(history, list) or len(history) != latest:
            raise ValueError("The installed master history is unavailable.")
        entry = history[revision - 1]
        digest = entry.get("hash") if isinstance(entry, dict) else None
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("The selected master history reference is invalid.")
        path = library._root() / "designs" / "master" / "history" / f"{revision:08d}.json"
        record = library._read(path)
        if (type(record.get("revision")) is not int or record["revision"] != revision
                or record.get("default") != digest):
            raise ValueError("The selected master history failed its integrity check.")
    if not digest:
        return None
    profile = SimpleNamespace(contract="", template=MASTER_PREFIX + digest)
    source = source_for(profile)
    # Preserve existing DOCX limit, including a file that grows after stat.
    if source.stat().st_size > MAX_DOCX_BYTES:
        raise ValueError("The installed master exceeds the Word file limit.")
    with source.open("rb") as stream:
        data = stream.read(MAX_DOCX_BYTES + 1)
    if len(data) > MAX_DOCX_BYTES:
        raise ValueError("The installed master exceeds the Word file limit.")
    source_hash = hashlib.sha256(data).hexdigest()
    metadata = _metadata(profile, digest)
    expected = metadata["source_sha256"] if "companion_sha256" in metadata else digest
    if source_hash != expected:
        raise ValueError("The installed master failed its integrity check.")
    return {"revision": revision, "hash": digest, "source_hash": expected,
            "size": len(data), "bytes": data}


def fingerprint(profile):
    return _digest(profile)


def _inspection_order(inspection):
    from app.monthly_report_model import known_sections, default_sections
    known = {section.key for section in known_sections()}
    found = tuple(dict.fromkeys(item.section for item in inspection.items
                               if item.part == "word/document.xml" and item.section in known))
    # All core sections remain available even in partially populated references.
    return (*found, *(section.key for section in default_sections() if not section.appendix and section.key not in found))


def master_section_order(profile):
    """Immutable per-hash design metadata; legacy masters are inspected once."""
    digest = _digest(profile)
    if not digest or not is_master(profile):
        return ()
    root = library._root() / "designs" / "master"
    metadata = root / "metadata" / (digest + ".json")
    if metadata.exists():
        return tuple(library._read(metadata).get("section_order", ()))
    from app.monthly_report_import import inspect_docx
    source = source_for(profile)
    if source is None:
        return ()
    order = _inspection_order(inspect_docx(source))
    library._atomic_write(metadata, library._store_json_bytes({"schema": 1, "hash": digest, "section_order": order}))
    return order


def pin(profile, *, latest_master=False, preserve_legacy=False):
    selected = profile
    explicit = profile.template.startswith((PREFIX, MASTER_PREFIX, BUILTIN_PREFIX))
    if not explicit and not profile.imported_from:
        installed = state(profile.contract)
        site_design = installed.get("profiles", {}).get(profile.key)
        master = master_state().get("default", "")
        if site_design:
            selected = replace(profile, template=PREFIX + site_design)
        elif master and not preserve_legacy:
            # A fresh report opts into the company default once. The returned
            # profile pins exact bytes rather than leaving a dynamic fallback.
            selected = replace(profile, template=MASTER_PREFIX + master)
        elif installed.get("default"):
            selected = replace(profile, template=PREFIX + installed["default"])
        else:
            selected = replace(profile, template=BUILTIN_PREFIX + profile.template)
    if latest_master and (is_master(selected) or selected.template.startswith(BUILTIN_PREFIX)):
        digest = master_state().get("default", "")
        if digest:
            selected = replace(selected, template=MASTER_PREFIX + digest)
    digest = _digest(selected)
    prefix = MASTER_PREFIX if is_master(selected) else PREFIX
    if digest:
        selected = replace(selected, template=prefix + digest)
    if digest and is_master(selected) and (not selected.section_order or latest_master):
        selected = replace(selected, section_order=master_section_order(selected))
    return selected


def install_master(source: Path, *, actor, expected_revision, companion_pdf=None):
    """Install a new default for fresh reports only, preserving every original and pin."""
    from tempfile import TemporaryDirectory
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_native_package import passive_docx
    from app.monthly_report_master_install_compat import prepare_master_working_copy
    from app.monthly_report_model import default_sections
    from app.monthly_report_objects import store_file

    actor = library._confirmation(actor, True)
    source = Path(source)
    inspection = inspect_docx(source)
    found = {item.section for item in inspection.items if item.section}
    missing = {section.key for section in default_sections() if not section.appendix} - found
    if missing:
        raise ValueError("The master needs every standard report section. Missing: " + ", ".join(sorted(missing)) + ".")

    detached, transformations = prepare_master_working_copy(source)
    with TemporaryDirectory(prefix="enfra-master-working-") as temporary:
        working = source
        working_hash = ""
        if detached is not None:
            working = Path(temporary) / "working.docx"
            working.write_bytes(detached)
            working_hash = hashlib.sha256(detached).hexdigest()
            if {item.section for item in inspect_docx(working).items if item.section} != found:
                raise ValueError("Master compatibility changed recognizable report sections; the original was preserved.")
        # Validate the exact bytes the renderer will use, before selecting them.
        passive_docx(working)
        digest, paired = _paired_metadata(working, inspection.sha256, companion_pdf)
        directory = library._root() / "designs" / "master"
        with library._locked(directory):
            current = master_state()
            if current["revision"] != expected_revision:
                raise library.RevisionConflict("The master design changed. Reopen design settings before updating it.")
            if current.get("default") == digest:
                return digest
            store_file(directory / (inspection.sha256 + ".docx"), source)
            if working_hash:
                store_file(directory / "working" / (working_hash + ".docx"), working)
            if companion_pdf is not None:
                store_file(directory / (paired["companion_sha256"] + ".pdf"), Path(companion_pdf))
            library._atomic_write(directory / "metadata" / (digest + ".json"), library._store_json_bytes(
                {"schema": 1, "hash": digest, "source_sha256": inspection.sha256,
                 "section_order": _inspection_order(inspection),
                 "working_sha256": working_hash or None,
                 "compatibility_transformations": list(transformations), **paired}))
            value = {"schema": 1, "revision": current["revision"] + 1, "default": digest,
                     "history": [*current.get("history", []), {"hash": digest, "actor": actor, "at": library._now()}]}
            library._atomic_write(directory / "history" / f'{value["revision"]:08d}.json', library._store_json_bytes(value))
            library._atomic_write(directory / "manifest.json", library._store_json_bytes(value))
        return digest

def install(source: Path, profile, *, actor, expected_revision, companion_pdf=None):
    """Save the reference's layout only; no source values enter the draft."""
    actor = library._confirmation(actor, True)
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_native_package import passive_docx
    inspection = inspect_docx(source)
    if not any(item.section for item in inspection.items):
        raise ValueError("Choose an ENFRA monthly report with recognizable section headings.")
    # Validate passive rendering before making the reference selectable.
    passive_docx(source)
    digest, paired = _paired_metadata(source, inspection.sha256, companion_pdf)
    directory = _directory(profile.contract)
    with library._locked(directory):
        current = state(profile.contract)
        if current["revision"] != expected_revision:
            raise library.RevisionConflict("Another report design was saved. Reopen the design settings before replacing it.")
        if current.get("profiles", {}).get(profile.key) == digest:
            return replace(profile, template=PREFIX + digest)
        from app.monthly_report_objects import store_file
        store_file(directory / (inspection.sha256 + ".docx"), source)
        if companion_pdf is not None:
            store_file(directory / (paired["companion_sha256"] + ".pdf"), Path(companion_pdf))
        if paired:
            library._atomic_write(directory / "metadata" / (digest + ".json"), library._store_json_bytes(
                {"schema": 1, "hash": digest, "section_order": _inspection_order(inspection), **paired}))
        value = {"schema": 1, "revision": current["revision"] + 1,
                 "default": current.get("default") or digest,
                 "profiles": {**current.get("profiles", {}), profile.key: digest},
                 "history": [*current.get("history", []), {"hash": digest, "profile": profile.key,
                              "actor": actor, "at": library._now()}]}
        library._atomic_write(directory / "history" / f'{value["revision"]:08d}.json', library._store_json_bytes(value))
        library._atomic_write(directory / "manifest.json", library._store_json_bytes(value))
    return replace(profile, template=PREFIX + digest)


def _advance_existing_master(directory, current, digest, actor):
    """Publish a new version only after immutable assets have been verified."""
    revision = current['revision'] + 1
    history = current.get('history')
    if not isinstance(history, list) or len(history) != current['revision']:
        raise library.LibraryError('The installed master history is unavailable.')
    value = {'schema': 1, 'revision': revision, 'default': digest,
             'history': [*history, {'hash': digest, 'actor': actor, 'at': library._now()}]}
    payload = library._store_json_bytes(value)
    library._atomic_write(directory / 'history' / f'{revision:08d}.json', payload)
    library._atomic_write(directory / 'manifest.json', payload)
    return revision


def reactivate_ar_parent(revision, *, actor, expected_revision):
    """Restore the verified predecessor of this AR rollout, not arbitrary history."""
    from types import SimpleNamespace
    from app.monthly_report_master_successor import PARENT, SUCCESSOR, _checked_parent
    actor = library._confirmation(actor, True)
    directory = library._root() / 'designs' / 'master'
    with library._locked(directory):
        current = master_state()
        if current['revision'] != expected_revision:
            raise library.RevisionConflict('The master design changed. Reopen design settings before updating it.')
        if current['default'] != SUCCESSOR:
            raise ValueError('The verified Accounts Receivable successor is not current.')
        current_profile = SimpleNamespace(contract='', template=MASTER_PREFIX + SUCCESSOR)
        _checked_parent(current_profile)
        snapshot = installed_master_download(revision)
        if snapshot is None or snapshot['hash'] != PARENT:
            raise ValueError('The selected master is not the verified predecessor.')
        profile = SimpleNamespace(contract='', template=MASTER_PREFIX + snapshot['hash'])
        render_source_for(profile)  # Also verify a compatibility working copy, if any.
        section_order = master_section_order(profile)
        from app.monthly_report_model import default_sections, known_sections
        required = {section.key for section in default_sections() if not section.appendix}
        known = {section.key for section in known_sections()}
        if not required <= set(section_order) <= known or len(section_order) != len(set(section_order)):
            raise ValueError('The historical master section list failed its integrity check.')
        return _advance_existing_master(directory, current, snapshot['hash'], actor)
