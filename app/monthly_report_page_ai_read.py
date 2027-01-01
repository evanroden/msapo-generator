"""The last reader for a PDF page that has no text after OCR (#1780, 1 January 2027).

A page's own text is read first, then local OCR. A page that still has no
text is sent, as a picture of that one page, to the AI reader, whose answer
is final. Only pages of the report's own PDF files go: never a spreadsheet
or workbook, whatever it holds. If the reader can't be reached, it is tried
once more; after that the page stays out of the report with a note, and
nothing waits on a person.
"""
from __future__ import annotations

from dataclasses import replace

# One upload's pages sent at most; the rest keep their note.
MAX_AI_PAGES_PER_FILE = 30
AI_READ_NOTE = "Page {number}: read by the AI reader."
AI_UNREAD_NOTE = ("Page {number}: no text could be read, even by the AI reader, "
                  "so it stays out of the report.")
AI_LIMIT_NOTE = ("{count} more page{s} had no readable text and were not sent to the AI reader "
                 "(at most {limit} a file), so they stay out of the report.")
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
    return tuple(number for number in image_numbers(content)
                 if not source.page_texts[number - 1].strip())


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
    from app.monthly_report_content_policy import suggested_pages

    numbers = unread_pages(content)
    if not numbers:
        return content, ()
    source = content.source
    notices = []
    if not reader.configured():
        notices.extend(AI_UNREAD_NOTE.format(number=number) for number in numbers)
        return content, tuple(notices)
    ask = ask or _ask
    texts = list(source.page_texts)
    read = []
    for number in numbers[:MAX_AI_PAGES_PER_FILE]:
        image = sources.page_image(profile, content, number)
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
    chosen = set(source.selected_pages) | (set(suggested_pages(updated)) & set(read))
    updated = replace(updated, selected_pages=tuple(sorted(chosen)))
    return replace(content, source=updated), tuple(notices)


def fill_unread_pages(profile, content):
    """The upload path's hook; the test suite replaces it so no test calls the API."""
    return read_unread_pages(profile, content)
