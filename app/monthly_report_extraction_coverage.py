"""Conservative, source-bound inventory of *observable* Monthly extraction.

This ledger does not grant source admission, AI approval, page consent or export
permission. An unrepresented item remains reviewable; it is never called imported
because a file was accepted. Per-element receipts are report-local and inert
outside this display.
"""
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
import json


STATES = frozenset({"applied", "review", "excluded", "blocked"})
RECEIPT_VERSION = 2
MAX_RECEIPTS = 2500
MAX_RECEIPT_TEXT = 1500


@dataclass(frozen=True)
class CoverageItem:
    source_id: str
    source_sha256: str
    source_fingerprint: str
    item_id: str
    kind: str
    page: int
    digest: str
    state: str
    reason: str
    destination: str = ""
    location: str = ""

    def __post_init__(self):
        if self.state not in STATES:
            raise ValueError("Each item must have exactly one coverage state.")


@dataclass(frozen=True)
class CoverageLedger:
    source_id: str
    fingerprint: str
    filename: str
    pages: int
    bytes: int | None
    sections: int | None
    tables: int | None
    images: int
    rows: int | None
    facts: int
    ai_attempts: int | None
    ai_pages_covered: int | None
    items: tuple[CoverageItem, ...]
    compressed_images: int = 0
    deferred_review: int = 0
    deferred_excluded: int = 0
    deferred_applied: int = 0
    by_page: bool = False  # A PDF or picture file: a person decides each page of it.

    @property
    def limited(self):
        return any(item.state == "blocked" for item in self.items)

    @property
    def unread_pages(self):
        return len({item.page for item in self.items
                    if item.page > 0 and item.kind == "visual"
                    and item.state == "blocked"})

    @property
    def needs_review(self):
        return self.deferred_review + sum(item.state in ("review", "blocked") for item in self.items)

    @property
    def questions(self):
        """How many decisions are open, and not how many rows: each page of a PDF, the whole of any other file,
        and each note of the reader.
        """
        still_open = [item for item in self.items if item.state in ("review", "blocked")]
        if self.by_page:
            return len({item.page or item.item_id for item in still_open})
        notes = sum(item.kind == "notice" for item in still_open)
        return notes + bool(len(still_open) > notes or self.deferred_review)

    @property
    def applied(self):
        return self.deferred_applied + sum(item.state == "applied" for item in self.items)

    @property
    def excluded(self):
        return self.deferred_excluded + sum(item.state == "excluded" for item in self.items)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             default=str, separators=(",", ":")).encode()).hexdigest()


def _receipt(item, draft, reason):
    return json.dumps({"version": RECEIPT_VERSION, "contract": draft.profile.contract,
                       "profile": draft.profile.key,
                       "sites": sorted(site.key for site in draft.profile.facilities),
                       "period": draft.period.key, "source": item.source_id,
                       "sha256": item.source_sha256, "revision": item.source_fingerprint,
                       "item": item.item_id, "digest": item.digest, "reason": reason},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _exclusion_reason(draft, item):
    site_keys = sorted(site.key for site in draft.profile.facilities)
    for raw in getattr(draft, "source_coverage_receipts", ()):
        try:
            receipt = json.loads(raw)
            if (isinstance(receipt, dict) and receipt.get("version") == RECEIPT_VERSION
                    and receipt.get("contract") == draft.profile.contract
                    and receipt.get("profile") == draft.profile.key
                    and receipt.get("sites") == site_keys
                    and receipt.get("period") == draft.period.key
                    and receipt.get("source") == item.source_id
                    and receipt.get("sha256") == item.source_sha256
                    and receipt.get("revision") == item.source_fingerprint
                    and receipt.get("item") == item.item_id
                    and receipt.get("digest") == item.digest
                    and isinstance(receipt.get("reason"), str)
                    and 8 <= len(receipt["reason"].strip()) <= 300):
                return receipt["reason"]
        except (ValueError, TypeError):
            continue
    return ""


def exclude_from_coverage(draft, item, reason, *, content=None):
    """Record an explicit exclusion; never edit the original or bypass preflight."""
    if item.state != "review":
        raise ValueError("Only reviewable items may receive a reasoned exclusion.")
    reason = reason.strip()
    if not 8 <= len(reason) <= 300:
        raise ValueError("Provide an exclusion reason between 8 and 300 characters.")
    if item.source_id not in {source.id for source in draft.sources}:
        raise ValueError("The source is no longer present.")
    source = next(source for source in draft.sources if source.id == item.source_id)
    if source.sha256 != item.source_sha256 or source.fingerprint != item.source_fingerprint:
        raise ValueError("The source changed. Inspect the current item.")
    # Re-evaluate membership and current state against the saved source before
    # issuing a receipt: stale requests must not approve a replaced element.
    current = source_coverage(draft, source, content)
    matching = [row for row in current.items
                if row.item_id == item.item_id and row.digest == item.digest]
    if len(matching) != 1 or matching[0].state != "review":
        raise ValueError("The coverage item changed. Review it again.")
    record = _receipt(item, draft, reason)
    kept = []
    site_keys = sorted(site.key for site in draft.profile.facilities)
    for value in getattr(draft, "source_coverage_receipts", ()):
        try:
            prior = json.loads(value)
            if ((prior.get("source"), prior.get("item"), prior.get("contract"),
                 prior.get("period")) == (item.source_id, item.item_id,
                                           draft.profile.contract, draft.period.key)
                    and (prior.get("version") == 1
                         or (prior.get("profile") == draft.profile.key
                             and prior.get("sites") == site_keys))):
                continue
        except (AttributeError, ValueError, TypeError):
            pass
        kept.append(value)
    if len(kept) >= MAX_RECEIPTS:
        raise ValueError("Coverage receipt limit reached; resolve older entries.")
    return replace(draft, source_coverage_receipts=(*kept, record))


def _rest_of(draft, source):
    """What the rest of a file is left out of: this report, its month and this reading of the file."""
    return {"version": 3, "source": source.id, "rest": _digest((
        draft.profile.contract, draft.profile.key, sorted(site.key for site in draft.profile.facilities),
        draft.period.key, source.sha256, source.page_texts))}


def _rest_records(draft, source):
    """The stored decisions about the rest of a file that still hold, by their own line."""
    lines = [line for line in draft.source_coverage_receipts if '"rest":' in line and source.id in line]
    expected = _rest_of(draft, source) if lines else {}
    records = {}
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and {name: record.get(name) for name in expected} == expected:
            records[line] = record
    return records


def rest_left_out(draft, source):
    """The decision that what this report does not show of a file stays out of it, or None."""
    return next(iter(_rest_records(draft, source).values()), None)


def leave_rest_out(draft, source, *, before=None, undo=False):
    """Record that decision, or take it back. Neither the original nor a section of the report changes.

    `before` says how the file's pictures stood, so that taking it back can restore that.
    """
    known = _rest_records(draft, source)
    kept = tuple(line for line in draft.source_coverage_receipts if line not in known)
    if undo:
        return replace(draft, source_coverage_receipts=kept)
    if len(kept) >= MAX_RECEIPTS:
        raise ValueError("Coverage receipt limit reached; resolve older entries.")
    record = _rest_of(draft, source)

    def line(**more):
        return json.dumps({**record, **more}, sort_keys=True, separators=(",", ":"))

    full = line(before=before) if before else line()
    # A saved report takes no longer line. Then the decision still counts, and only how the pictures stood is lost.
    return replace(draft, source_coverage_receipts=(*kept, full if len(full) <= MAX_RECEIPT_TEXT else line()))


def source_coverage(draft, source, content=None, *, byte_count=None, include_word_rows=True):
    """Inventory every parser-visible page, table row, image and reading notice.

    SourceContent is optional after a cold reload. Without it, workbook row
    enumeration is explicitly limited rather than returning a false zero.
    """
    from app.monthly_report_source_scope import source_uses, _covered_use
    from app.monthly_report_source_readiness import gating_reading_notices, noted_page, page_decided
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_source_rows import Settled, left_out_pages, settled_pages, settled_rows
    from app.ocr import SUPPORTED_IMAGE_SUFFIXES
    # Hash the large extracted source once, never once per ledger element. The
    # same goes for a page's text: a sheet's rows all belong to one large page.
    source_revision = source.fingerprint
    left_out = left_out_pages(source)
    from app.monthly_report_source_revision import same_source_reading
    stale_content = content is not None and not same_source_reading(source, content.source)
    if stale_content:
        # Editable classifications and decisions may legitimately differ, but
        # a cached table or picture must belong to this exact native reading.
        # Do not relabel a foreign or stale extraction as the current source.
        content = None
    uses = tuple(source_uses(draft, source.id))
    accepted = tuple(use for use in uses
                     if use[0] in {"text", "rows", "follow_up", "organization"}
                     and _covered_use(use, source, draft.profile, draft.period, sources=draft.sources))
    rows = tuple(getattr(content, "tables", ()) or ())
    word_tables = tuple(getattr(content, "docx_tables", ()) or ()) if source.suffix == ".docx" else ()
    pictures = tuple(getattr(content, "image_items", ()) or ())
    candidate_images = {int(n) for n in source.needs_vision if type(n) is int}
    candidate_images.update(n for n, _ in pictures if type(n) is int)
    candidate_images.update(source.selected_pages if source.suffix in (".png", ".jpg", ".jpeg",
                           ".webp", ".tif", ".tiff", ".heic", ".heif", ".hif", ".bmp", ".mpo") else ())
    from app.monthly_report_model import used_block_keys
    included_blocks = used_block_keys(draft)
    # Parse a report's persisted exclusions once, not once for every table
    # row. An otherwise valid 2,500-receipt workbook must remain bounded.
    exclusions = {}
    legacy_exclusions = set()
    site_keys = sorted(site.key for site in draft.profile.facilities)
    for raw in getattr(draft, "source_coverage_receipts", ()):
        try:
            receipt = json.loads(raw)
            if (isinstance(receipt, dict)
                    and receipt.get("version") in (1, RECEIPT_VERSION)
                    and receipt.get("contract") == draft.profile.contract
                    and receipt.get("period") == draft.period.key
                    and receipt.get("source") == source.id
                    and receipt.get("sha256") == source.sha256
                    and receipt.get("revision") == source_revision
                    and isinstance(receipt.get("item"), str)
                    and isinstance(receipt.get("digest"), str)
                    and isinstance(receipt.get("reason"), str)
                    and 8 <= len(receipt["reason"].strip()) <= 300):
                identity = (receipt["item"], receipt["digest"])
                if receipt["version"] == 1:
                    legacy_exclusions.add(identity)
                elif (receipt.get("profile") == draft.profile.key
                      and receipt.get("sites") == site_keys):
                    exclusions[identity] = receipt["reason"]
        except (TypeError, ValueError):
            continue
    # What a person already did with this file: its reviewed rows and tables, and
    # the original pages they put in the report.
    settled = settled_rows(draft, source, content, uses=uses, accepted=accepted) if content is not None else {}
    done_pages = settled_pages(source, content, settled) if settled else {}
    if source.selected_pages and source.suffix != ".docx" and (source.suffix == ".pdf" or candidate_images):
        from app.monthly_report_source_manifest import _reviewed_images
        done_pages.update((number, Settled(key, "Reviewed original page attached in the report."))
                          for number, key in _reviewed_images(draft, source).items())
    rest = rest_left_out(draft, source)

    def outcome(done, open_reason):
        """The state of one element, from what a person did with it."""
        return ({"state": "review", "reason": open_reason} if done is None else
                {"state": "applied" if done.section else "excluded", "reason": done.reason, "destination": done.section})

    items = []

    def add(item_id, kind, page, value, *, state="review", reason="", destination="", location=""):
        item = CoverageItem(source.id, source.sha256, source_revision, item_id, kind,
                            page, _digest(value), state, reason, destination, location)
        # Native page omission remains a current source-bound human decision.
        if page in left_out and item.state != "applied":
            item = replace(item, state="excluded",
                           reason="Explicitly omitted original page (current page receipt).")
        if item.state == "review":
            exclusion = exclusions.get((item.item_id, item.digest))
            if exclusion:
                item = replace(item, state="excluded", reason=exclusion)
            elif (item.item_id, item.digest) in legacy_exclusions:
                item = replace(item, reason="Previous exclusion was recorded without report-site scope; confirm it for this report.")
        # The reader's notes still matter to what the report does show of this file.
        if rest and item.state in ("review", "blocked") and kind != "parser" and (kind != "notice" or not uses):
            item = replace(item, state="excluded", reason="Left out of this report with the rest of its file.")
        items.append(item)

    if stale_content:
        add("source:stale-extraction", "parser", 0, source.sha256, state="blocked",
            reason="Cached extraction does not match this original or its current reading; reopen the source.")

    page_count = len(source.page_texts)
    for number, text in enumerate(source.page_texts, 1):
        if text.strip():
            matching = next(((use[1], use[2]) for use in accepted
                             if use[0] == "text" and isinstance(use[2], str)
                             and text.strip() in use[2]
                             and any(ref.startswith(f"{source.id}:{number}:")
                                     for ref in use[3])), None)
            if matching:
                add(f"page:{number}:text", "text", number, text,
                    state="applied", reason="Exact page text in an accepted contribution.",
                    destination=matching[0])
            else:
                add(f"page:{number}:text", "text", number, text, **outcome(
                    done_pages.get(number), "Parsed text has no exact accepted full-page destination."))
        elif number not in candidate_images:
            add(f"page:{number}:empty", "text", number, "",
                state="blocked",
                reason="No readable text or identified image; verify against the original.")

        if number in candidate_images:
            # A scan-only page must not be mistaken for empty. A page-review
            # receipt alone does not prove a rendered image was attached.
            occurrences = []
            if number in source.selected_pages and dict(source.client_page_reviews).get(number) == page_fingerprint(source, number):
                from app.monthly_report_asset_review import asset_context, pending_asset_indexes
                from app.monthly_report_content_policy import page_allowed
                from app.monthly_report_section_uploads import page_identity
                for block in draft.blocks:
                    if (block.key not in included_blocks or block.source == "Omit" or not block.asset_hashes
                            or not page_allowed(source, number, profile=draft.profile, destination=block.key)):
                        continue
                    pending = set(pending_asset_indexes(block, draft.sources))
                    for index in range(len(block.asset_hashes)):
                        if index in pending:
                            continue
                        matches = {identity for ref in asset_context(block, index)
                                   if (identity := page_identity(ref)) is not None}
                        if matches == {(source.id, number)}:
                            occurrences.append(block.key)
            proof = len(occurrences) == 1
            destination = occurrences[0] if proof else ""
            add(f"page:{number}:visual", "visual", number,
                (number, tuple(identity for n, identity in pictures if n == number)),
                state="applied" if proof else "blocked",
                reason=("Reviewed attached image with source provenance." if proof else
                        "Image-only or embedded visual needs native page/image review."),
                destination=destination)

    for table_number, table in enumerate(rows, 1):
        from app.monthly_report_sources import worksheet_row_locations
        locations = worksheet_row_locations(table) if source.suffix == ".xlsx" else ()
        for row_number, row in enumerate(table.rows, 1):
            add(f"table:{table_number}:row:{row_number}", "row", table_number, (table.columns, row),
                **outcome(settled.get((table_number, row_number)), "Source row has no exact accepted destination."),
                location=(locations[row_number - 1] if locations else
                          "Worksheet row location unavailable in this saved extraction."
                          if source.suffix == ".xlsx" else ""))
    deferred = Counter()
    excluded_ids = {identity for identity, _ in exclusions}
    for table in word_tables:
        if not table.row_digests:
            add(f"word:{table.item_id}:empty", "table", table.item_number,
                (table.part, table.position), state="blocked",
                reason="This original Word table has no readable rows; inspect the original item.")
        row_prefix = f"word:{table.item_id}:row:"
        if not include_word_rows:
            for index, (digest, role) in enumerate(zip(table.row_digests, table.row_roles), 1):
                identity = row_prefix + str(index)
                done = settled.get((table.item_number, index))
                value = (table.part, table.position, table.word_section, index, digest, role)
                deferred["applied" if done and done.section and role != "repeated_header" else
                         "excluded" if done or rest or table.item_number in left_out or role == "repeated_header"
                         or identity in excluded_ids and (identity, _digest(value)) in exclusions else "review"] += 1
            continue
        for index, (digest, role) in enumerate(zip(table.row_digests, table.row_roles), 1):
            done = (Settled("", "Proved repeated Word header; its original row is retained.")
                    if role == "repeated_header" else settled.get((table.item_number, index)))
            add(row_prefix + str(index), "row", table.item_number,
                (table.part, table.position, table.word_section, index, digest, role),
                **outcome(done, "Original Word row retained; no exact accepted row destination is proved."))
    if len(rows) > page_count:
        add("tables:page-mismatch", "parser", 0, (len(rows), page_count),
            state="blocked",
            reason="Parsed table indexes exceed the retained source items; re-read the original.")
    if content is None and source.suffix in (".csv", ".xlsx", ".docx"):
        add("tables:unavailable", "parser", 0, source.sha256, state="blocked",
            reason="Table-row inventory unavailable after reload; inspect saved extraction.")

    for fact in source.facts:
        page = fact.page if type(fact.page) is int and 1 <= fact.page <= page_count else 0
        matching = next((use[1] for use in accepted
                         if use[0] == "text" and isinstance(use[2], str)
                         and fact.text.strip() and fact.text.strip() in use[2]
                         and page and any(ref.startswith(f"{source.id}:{page}:") for ref in use[3])), "")
        add("fact:" + fact.id, "fact", page, (fact.kind, fact.text, fact.quote), **outcome(
            Settled(matching, "Exact accepted fact in destination.") if matching else done_pages.get(page),
            "Classified fact is not confirmed in an accepted destination."))

    # The same notes ask here as in the file's own review, so a file that is
    # finished there is not reported as limited here.
    gating = set(gating_reading_notices(draft.profile, source)) if source.notices else set()
    for number, notice in enumerate(source.notices, 1):
        page = noted_page(notice, page_count)
        asking = notice in gating or (page is not None and not page_decided(source, page, profile=draft.profile))
        add(f"notice:{number}", "notice", page if page is not None else 0, notice,
            state="blocked" if asking else "excluded",
            reason=("Reader limitation: " + notice[:220] if asking
                    else "Known reader description, not a missing element." if page is None
                    else "Current source-page decision accounts for this note."))

    if not items:
        add("source:unexamined", "parser", 0, source.sha256, state="blocked",
            reason="No extracted elements are available for this source.")

    # The current reader has no persisted, per-page paid-AI attempt receipt;
    # null is deliberate, rather than interpreting accepted facts as 100% AI coverage.
    row_count = (None if content is None and source.suffix in (".csv", ".xlsx", ".docx") else
                 sum(len(t.rows) for t in rows) + sum(len(t.row_digests) for t in word_tables))
    return CoverageLedger(source.id, source_revision, source.filename, page_count,
                          byte_count, None,
                          len(rows) + len(word_tables) if content is not None else None, len(candidate_images), row_count,
                          len(source.facts), None, None, tuple(items),
                          compressed_images=_compressed_for_source(source),
                          deferred_review=deferred["review"], deferred_excluded=deferred["excluded"],
                          deferred_applied=deferred["applied"],
                          by_page=source.suffix == ".pdf" or source.suffix in SUPPORTED_IMAGE_SUFFIXES)


def _compressed_for_source(source) -> int:
    """Kept originals compressed from this source's own bytes (#1243)."""
    from app.monthly_report_image_upload import _original_index_entries
    return sum(1 for entry in _original_index_entries()
               if entry.get("compressed_to")
               and entry.get("original") == source.sha256 + ".orig")


def compressed_file_count() -> int:
    """Total files compressed for report use, originals kept (#1243)."""
    from app.monthly_report_image_upload import compressed_original_count
    return compressed_original_count()


def all_sources_summary(ledgers):
    ledgers = tuple(ledgers)
    return {"files": len(ledgers), "useful_items_added": sum(x.applied for x in ledgers),
            "issues": sum(x.questions for x in ledgers),
            "files_limited": sum(x.limited for x in ledgers),
            "pages_unread": sum(x.unread_pages for x in ledgers),
            "compressed_files": compressed_file_count()}


def exact_manifest_scores(ledgers, manifest):
    """Evaluate an independently authored manifest; no guessed reader recall.

    Entries are mappings with source_id, item_id, destination, and exact digest.
    Counts represent the explicit manifest only, not every semantic fact.
    """
    # An independent manifest describes physical occurrences, not repeated
    # votes. Ambiguous identities must not inflate recall or precision, or let
    # the last of two contradictory ledger rows silently win.
    ledgers = tuple(ledgers)
    observed = {}
    for ledger in ledgers:
        source_hash = None
        for item in ledger.items:
            if item.source_id != ledger.source_id or item.source_fingerprint != ledger.fingerprint:
                raise ValueError("Coverage item does not belong to its source ledger revision.")
            if source_hash is None:
                source_hash = item.source_sha256
            elif source_hash != item.source_sha256:
                raise ValueError("Coverage ledger mixes different original source hashes.")
            key = (item.source_id, item.item_id)
            if key in observed:
                raise ValueError("Duplicate observed source-item identity in coverage ledgers.")
            observed[key] = item
    by_destination = {}
    supported = 0
    expected = set()
    for entry in manifest:
        key = (entry["source_id"], entry["item_id"])
        if key in expected:
            raise ValueError("Duplicate expected source-item identity in coverage manifest.")
        expected.add(key)
        item = observed.get(key)
        dest = entry["destination"]
        total, found = by_destination.get(dest, (0, 0))
        success = bool(item and item.digest == entry["digest"]
                       and item.state == "applied" and item.destination == dest)
        by_destination[dest] = (total + 1, found + int(success))
        supported += int(success)
    claimed = sum(item.state == "applied" for ledger in ledgers for item in ledger.items)
    return {"recall_by_destination": {
                dest: (matched / total if total else None)
                for dest, (total, matched) in by_destination.items()},
            "exact_supported_precision": supported / claimed if claimed else None,
            "manifest_supported": supported, "claimed_applied": claimed}
