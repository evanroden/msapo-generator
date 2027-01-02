"""The last reader for a PDF page that has no text after OCR (#1780, 1 January 2027).

A page's own text is read first, then local OCR. A page that still has no
text is sent, as a picture of that one page, to the AI reader, whose answer
is final. Only pages of the report's own PDF files go: never a spreadsheet
or workbook, whatever it holds. If the reader can't be reached, it is tried
once more; after that the page stays out of the report with a note, and
nothing waits on a person.
"""
from __future__ import annotations

import re
from dataclasses import replace

# One upload's pages sent at most; the rest keep their note.
MAX_AI_PAGES_PER_FILE = 30
AI_READ_NOTE = "Page {number}: read by the AI reader."
AI_UNREAD_NOTE = ("Page {number}: no text could be read, even by the AI reader, "
                  "so it stays out of the report.")
AI_LIMIT_NOTE = ("{count} more page{s} had no readable text and were not sent to the AI reader "
                 "(at most {limit} a file), so they stay out of the report.")
_NOTES = tuple(re.compile(re.escape(note).replace(re.escape("{number}"), r"\d+")
                          .replace(re.escape("{count}"), r"\d+").replace(re.escape("{s}"), "s?")
                          .replace(re.escape("{limit}"), r"\d+"))
               for note in (AI_READ_NOTE, AI_UNREAD_NOTE, AI_LIMIT_NOTE))
AI_IMAGE_NOTE = "Page {number}: its picture could not be made, so it stays out of the report."
_NOTES = (*_NOTES, re.compile(re.escape(AI_IMAGE_NOTE).replace(re.escape("{number}"), r"\d+")))
_PROMPT = (
    "This is one page of a facilities maintenance document. Write out every word and "
    "number printed on it, in reading order, one printed line per line. Output only "
    "the page's text, with no commentary. If nothing is printed on it, output nothing."
)


def unread_pages(content):
    """PDF pages that have no text after the page's own text and OCR."""
    from app.monthly_report_sources import image_numbers
    source = content.source
    if source.suffix != ".pdf":
        return ()
    from app.monthly_report_content_policy import content_free
    return tuple(number for number in image_numbers(content)
                 if not source.page_texts[number - 1].strip()
                 or content_free(source.page_texts[number - 1]))


def is_reader_note(notice):
    """A note this reader left: it reports an outcome and asks nothing of a person."""
    return any(pattern.fullmatch(notice) for pattern in _NOTES)


def _ask(image_bytes, suffix):
    """One page picture to the AI reader; its text, or an error."""
    from app.ocr import _ocr_request, image_blocks_for_vision
    content = image_blocks_for_vision(image_bytes, suffix)
    content.append({"type": "text", "text": _PROMPT})
    return _ocr_request(content).strip()


def read_unread_pages(profile, content, *, ask=None):
    """Return (content, notices): every unread page sent once, and retried once."""
    from app import monthly_report_ai as reader
    from app import monthly_report_sources as sources

    numbers = unread_pages(content)
    if not numbers:
        return content, ()
    source = content.source
    notices = []
    from app import monthly_report_testing as testing
    if not reader.configured() or testing.scope() is not None:
        # Isolated testing never sends a page to an outside reader.
        notices.extend(AI_UNREAD_NOTE.format(number=number) for number in numbers)
        return content, tuple(notices)
    ask = ask or _ask
    texts = list(source.page_texts)
    read = []
    for number in numbers[:MAX_AI_PAGES_PER_FILE]:
        try:
            image = sources.page_image(profile, content, number)
        except (ValueError, OSError, RuntimeError, MemoryError):
            notices.append(AI_IMAGE_NOTE.format(number=number))
            continue
        text = ""
        for _ in range(2):
            try:
                text = ask(image.data, "." + image.extension).strip()
                break
            except Exception:  # noqa: BLE001 - the reader's failure is reported as a note
                continue
        if text:
            texts[number - 1] = text
            read.append(number)
            notices.append(AI_READ_NOTE.format(number=number))
        else:
            notices.append(AI_UNREAD_NOTE.format(number=number))
    rest = len(numbers) - MAX_AI_PAGES_PER_FILE
    if rest > 0:
        notices.append(AI_LIMIT_NOTE.format(count=rest, s="s" if rest != 1 else "",
                                            limit=MAX_AI_PAGES_PER_FILE))
    if not read:
        return content, tuple(notices)
    updated = replace(source, page_texts=tuple(texts),
                      notices=tuple(dict.fromkeys((*source.notices, *notices))))
    updated = _fill_empty_facts(updated, profile, content, read)
    # OCR boxes point into the old text: a page the AI reader read again has
    # none, so a price on it can't be taken as covered by an old box.
    spans = tuple(span for span in content.ocr_spans if span[0] not in read)
    return replace(content, source=updated, ocr_spans=spans), tuple(notices)


def _fill_empty_facts(source, profile, content, read=()):
    """Read the site and date from the new text where intake found none.

    Only empty fields are filled: anything already read or typed stays. The
    pages the reader just read count as read for this, while they keep their
    own page flags everywhere else.
    """
    from app.monthly_report_sources import suggest_facts
    readable = replace(source, needs_vision=tuple(n for n in source.needs_vision if n not in read))
    try:
        suggested = suggest_facts(readable, profile, tables=content.tables)
    except Exception:  # noqa: BLE001 - the page text is kept; the facts stay for a person
        return source
    filled = {name: getattr(suggested, name) for name in ("facility", "service_date", "service_month")
              if not getattr(source, name) and getattr(suggested, name)}
    return replace(source, **filled) if filled else source


def fill_unread_pages(profile, content):
    """The upload path's hook; the test suite replaces it so no test calls the API."""
    return read_unread_pages(profile, content)
