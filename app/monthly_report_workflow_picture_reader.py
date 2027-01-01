"""Identify organization pictures by the words printed inside them.

Everything is read locally and with bounded work. ``recognize`` finds explicitly
titled outage diagrams for a contract that updates them automatically; its label
is a suggestion until the caller checks its source, contract policy and
destination. ``printed_pages`` only suggests the page a picture belongs on, where
the Word text beside it leaves that open. The person still checks each picture there.
"""
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
from time import monotonic
from zipfile import BadZipFile, ZipFile

from PIL import Image, UnidentifiedImageError
from app.image_open import open_image
from app.monthly_report_metafiles import METAFILES, rasterize_metafile
from app.monthly_report_picture_titles import WORKFLOW_PICTURES, named_hours, names_procedure, one_page, title_pages

_MAX_PIXELS = 24_000_000  # a letter page scanned at 300 dpi has 8.4 million
_PATIENCE = 8  # seconds to spend on one upload's pictures; the rest stay a question
_COLUMNS = frozenset("address cell company department email facility hospital location mail mobile name number office "
                     "phone position role site telephone title".split())
_REACH = frozenset("cell email mail mobile phone telephone".split())
_JOB = re.compile(r"\b(?:administrator|analyst|assistant|coordinator|director|electrician|engineer|executive|foreman|lead"
                  r"|leader|manager|mechanic|officer|operator|planner|president|specialist|superintendent|supervisor"
                  r"|technician)s?\b")
_STEP = re.compile(r"\b(?:call|calls|dispatch|dispatched|if|notify|notified|outages?|repairs?|shut ?downs?|work orders?)\b")
_REACHED_AT = re.compile(r"\d{3}\D{1,2}\d{3}\D\d{4}|\S@\S")


def slot_from_heading(text):
    """Recognize one explicit workflow heading, never a body-text mention."""
    line = next((line.strip() for line in str(text).splitlines() if line.strip()), '')
    match = re.search(r'^workflow\s*([12])\b', line, re.IGNORECASE)
    if match is None or not re.search(r'\b(?:outages?|repairs?)\b', line, re.IGNORECASE):
        return ''
    words = re.sub(r'[^a-z0-9]+', ' ', line.casefold()).strip()
    night = bool(re.search(r'\b(?:non business hours|after hours|outside business hours)\b', words))
    without_night = re.sub(r'\b(?:non business hours|after hours|outside business hours)\b', '', words)
    day = bool(re.search(r'\b(?:business hours|daytime)\b', without_night))
    if day == night:
        return ''
    if match.group(1) == '1' and day:
        return 'business_hours_workflow'
    if match.group(1) == '2' and night:
        return 'after_hours_workflow'
    return ''


def _file_sha(path):
    digest = sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _heading(raw):
    return _words(raw)


def _words(raw, *, whole=False):
    """The words in a picture's top strip, or in all of it where they stand apart as in a chart."""
    if not shutil.which('tesseract'):
        return ''
    try:
        with open_image(BytesIO(raw), formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "HEIF")) as picture:
            if (picture.width < 320 or picture.height < 120
                    or picture.width * picture.height > _MAX_PIXELS):
                return ''
            picture.load()
            strip = picture.crop((0, 0, picture.width,
                                  picture.height if whole else max(120, picture.height // 5))).convert('RGB')
            strip.thumbnail((1800, 1800) if whole else (1600, 400))
            data = BytesIO()
            strip.save(data, format='PNG')
        result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '11' if whole else '6'],
                                input=data.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=4, check=False)
        return result.stdout.decode('utf-8', 'replace')[:20000 if whole else 2000] if result.returncode == 0 else ''
    except (OSError, ValueError, UnidentifiedImageError, subprocess.TimeoutExpired,
            Image.DecompressionBombError):
        return ''


@lru_cache(maxsize=32)
def _scan(path_text, digest, size, mtime_ns, candidates):
    path = Path(path_text)
    try:
        if _file_sha(path) != digest:
            return ()
        found = defaultdict(list)
        with ZipFile(path) as archive:
            for identity, part in candidates:
                info = archive.getinfo(part)
                if info.file_size > 10 * 1024 * 1024:
                    continue
                slot = slot_from_heading(_heading(archive.read(info)))
                if slot:
                    found[slot].append(identity)
        # A duplicated label requires an explicit choice; never pick the first.
        return tuple((ids[0], slot) for slot, ids in found.items() if len(ids) == 1)
    except (OSError, ValueError, BadZipFile, KeyError, RuntimeError):
        return ()


def recognize(path, inspection, *, verify=False):
    """Return unique source item IDs mapped to explicit workflow titles."""
    if path is None:
        return {}
    path = Path(path)
    candidates = tuple((item.id, item.image_part) for item in inspection.items
                       if item.kind == 'image' and item.part == 'word/document.xml'
                       and item.section == 'organization' and not item.image_role
                       and item.suggested_slot in ('', 'org_chart')
                       and item.image_part.startswith('word/media/')
                       and item.image_width >= 320 and item.image_height >= 120)
    if not candidates or len(candidates) > 8 or len({part for _, part in candidates}) != len(candidates):
        return {}
    try:
        stat = path.stat()
        if verify and _file_sha(path) != inspection.sha256:
            return {}
        return dict(_scan(str(path), inspection.sha256, stat.st_size, stat.st_mtime_ns, candidates))
    except OSError:
        return {}


def printed_page(opening):
    """The page a picture's first printed lines name: "" when they fit two, None when none."""
    lines = [line for line in opening.splitlines() if re.search(r'[A-Za-z]{2}', line)][:3]
    words, pages = ' '.join(lines), {page for line in lines for page in title_pages(line)}.difference(WORKFLOW_PICTURES)
    # An outage page without its hours could be either one: they may be printed further down.
    if names_procedure(words):
        pages.update(slot for slot, named in zip(WORKFLOW_PICTURES, named_hours(words)) if named)
    numbered = re.search(r'\bworkflow\s*([12])\b', words, re.IGNORECASE)
    if numbered and pages & set(WORKFLOW_PICTURES):
        pages.add(WORKFLOW_PICTURES[int(numbered.group(1)) - 1])  # Its number and its hours have to agree.
    for line in lines:
        columns = set(re.findall(r'[a-z]+', line.casefold())) & _COLUMNS
        if 'name' in columns and columns & _REACH and len(columns) >= 3:
            pages.add('contact_matrix')
    return one_page(tuple(pages))


def _shows_a_team(text):
    """Job titles without phone numbers, addresses or the steps of a procedure."""
    words = ' '.join(re.findall(r'[a-z]+', text.casefold()))
    return len(_JOB.findall(words)) >= 3 and len(_STEP.findall(words)) < 2 and not _REACHED_AT.search(text)


@lru_cache(maxsize=32)
def _read_pages(path_text, digest, size, mtime_ns, candidates, charted):
    path, pages, silent, deadline = Path(path_text), {}, {}, monotonic() + _PATIENCE
    try:
        if _file_sha(path) != digest:
            return ()
        with ZipFile(path) as archive:
            for identity, part, any_page in candidates:
                info = archive.getinfo(part)
                if info.file_size > 10 * 1024 * 1024 or monotonic() > deadline:
                    continue
                raw, suffix = archive.read(info), Path(part).suffix.lower()
                try:
                    raw = rasterize_metafile(raw, suffix) if suffix in METAFILES else raw
                except (ValueError, OSError):
                    continue  # A drawing that cannot be shown stays a question.
                page = printed_page(_heading(raw))
                if page:
                    pages[identity] = page
                elif page is None and any_page:
                    silent[identity] = raw
    except (OSError, ValueError, BadZipFile, KeyError, RuntimeError):
        return ()
    if not charted and 'org_chart' not in pages.values() and len(silent) <= 3:
        teams = [identity for identity, raw in silent.items()
                 if monotonic() < deadline and _shows_a_team(_words(raw, whole=True))]
        if len(teams) == 1 and monotonic() < deadline:  # Each one was read: no second chart went unseen.
            pages[teams[0]] = 'org_chart'
    return tuple(pages.items())


def printed_pages(path, inspection, titles, named):
    """Organization pictures whose own pixels name their page: {item id: page}.

    ``titles`` tells what the Word text leaves open for a picture, ``named`` the page
    each one has so far. A picture that fits two pages, and a page that two pictures
    name, are left to the person. Order and size never decide.
    """
    if path is None:
        return {}
    path, used = Path(path), Counter(item.image_part for item in inspection.items if item.kind == 'image')
    open_to, candidates = {}, []
    for item in sorted(inspection.items, key=lambda item: item.section != 'organization'):
        if (item.kind != 'image' or item.part != 'word/document.xml' or not item.position or item.image_role
                or item.section not in ('organization', '', 'cover', 'other', 'unmatched')
                or item.suggested_slot not in ('', 'org_chart', 'cover_photo', *WORKFLOW_PICTURES)
                or used[item.image_part] != 1 or not item.image_part.startswith('word/media/')
                or Path(item.image_part).suffix.lower() not in METAFILES
                and not (item.image_width >= 320 and item.image_height >= 120)):
            continue
        # Outside the organization section only an outage procedure is recognized by its words.
        pages = titles.left_open(item.id)
        pages = pages if item.section == 'organization' else tuple(page for page in pages if page in WORKFLOW_PICTURES)
        if pages and len(candidates) < 8:
            open_to[item.id] = pages
            candidates.append((item.id, item.image_part, 'org_chart' in pages))
    if not candidates:
        return {}
    settled = [page for identity, page in named.items() if identity not in open_to]
    try:
        stat = path.stat()
        found = dict(_read_pages(str(path), inspection.sha256, stat.st_size, stat.st_mtime_ns, tuple(candidates),
                                 'org_chart' in settled))
    except OSError:
        return {}
    pages = {identity: page for identity, page in found.items() if page in open_to[identity]}
    taken = Counter([*pages.values(), *(page for identity, page in named.items() if identity not in pages)])
    return {identity: page for identity, page in pages.items() if taken[page] == 1}
