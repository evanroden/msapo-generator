"""Cover a vendor's prices on a printed source page (#1780, 1 January 2027).

A vendor page that shows prices goes into the report with every price
covered by a solid box, with no step for the person. ENFRA's own pages
(the maintenance section's in-house work and the Accounts Receivable
statement) print as they are.

The box is painted into the print raster, so the report holds no text
under it: a printed source page is a picture, never a text layer. A page
is covered only when every price the page's text shows can be placed on
the page. When one cannot, the page is not printed at all.
"""
from __future__ import annotations

import re
from collections import Counter

# ENFRA's own work, what is billed to the client, and ENFRA's own asset
# tracker (its replacement values) keep their amounts.
KEEP_PRICE_DESTINATIONS = frozenset({"vendor_reports", "accounts_receivable_pdf", "end_of_life"})

_CURRENCY = re.compile(r"^(?:[$€£¥]|USD|CAD|EUR|GBP)$", re.I)
_MONEY_TOKEN = re.compile(
    r"[$€£¥]|^\(?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?[.,;:]?$|^\(?-?\d+\.\d{2}\)?[.,;:]?$")
_DIGIT = re.compile(r"\d")
# Points between a number and its unit in one cell ("80 psi"); wider is another cell.
_UNIT_GAP = 6
# The technical units the content policy knows, so a reading in any of them stays.
# Words that are also plain English or money words ("m" for millions, "in",
# "l", "g", "v") are left out: a covered reading is the safe side of that doubt.
_UNIT = re.compile(r"^(?:psi[ga]?|°[fc]?|deg(?:rees)?|[fc]|gpm|cfm|kw|kwh|mw|mwh|hp|ppm|ppb|%|percent|"
                   r"amps?|amperes?|volts?|vac|hz|khz|rpm|ft|inches|mm|cm|m3|m³|lbs?|kg|"
                   r"gal(?:lons?)?|liters?|litres?|tons?|tonnes?|mbh|btu|inwc|in\.?\s*wc|bar|kpa|pa|"
                   r"us/cm|µs/cm|hours?|hrs?|minutes?|mins?|seconds?|secs?)[.,;:)]?$", re.I)


def keeps_prices(destination) -> bool:
    return destination in KEEP_PRICE_DESTINATIONS


def covers_prices(destination) -> bool:
    """A vendor's source page in this section prints with its prices covered."""
    from app.monthly_report_sources import PAGE_DESTINATIONS
    return destination in PAGE_DESTINATIONS and not keeps_prices(destination)


def needs_cover(source, page, destination) -> bool:
    """This page prints here only as its picture with the prices covered."""
    from app.monthly_report_mbcx_financial_pages import has_financial_page_review
    return (covers_prices(destination) and 1 <= page <= len(source.page_texts)
            and page_has_price(source.page_texts[page - 1])
            and not has_financial_page_review(source, page))


def uncovered_price_assets(profile, source, page, block, reference):
    """Indexes of this page's pictures in `block` that are not its covered picture."""
    if not needs_cover(source, page, block.key):
        return ()
    from app.monthly_report_asset_review import asset_context
    from app.monthly_report_sources import covered_page_assets
    covered = covered_page_assets(profile, source, page)
    return tuple(index for index, asset in enumerate(block.asset_hashes)
                 if reference in asset_context(block, index) and asset not in covered)


def page_has_price(text: str) -> bool:
    """A price in the text, or a price column heading ("Unit price") with
    amounts below it, though the text puts other cells between them."""
    from app.monthly_report_content_policy import contains_price, price_column
    if contains_price(text):
        return True
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for n, line in enumerate(lines):
        if price_column(line) and not _DIGIT.search(line):
            if any(_money(word) for later in lines[n + 1:] for word in later.split()):
                return True
    return False


def _lines(page):
    """Native words grouped into printed lines, in reading order."""
    grouped = {}
    for x0, y0, x1, y1, word, block, line, _ in page.get_text("words"):
        grouped.setdefault((block, line), []).append(((x0, y0, x1, y1), word))
    return list(grouped.values())


def _money(word):
    return bool(_MONEY_TOKEN.search(word))


def _column_ranges(lines):
    """Horizontal extent of each price heading ("Unit Price", "Amount")."""
    from app.monthly_report_content_policy import price_column
    ranges = []
    for words in lines:
        for index, (box, word) in enumerate(words):
            end = box
            if index + 1 < len(words):
                pair = word + " " + words[index + 1][1]
                if price_column(pair) and not _DIGIT.search(pair):
                    end = words[index + 1][0]
                    ranges.append((box[0] - 6, end[2] + 6, box[3]))
                    continue
            if price_column(word) and not _DIGIT.search(word):
                ranges.append((box[0] - 6, end[2] + 6, box[3]))
    return ranges


def cover_boxes(page, page_text: str, ocr_lines=()):
    """Page boxes that hide every price on the page, or None if one can't be placed.

    `ocr_lines` holds (text, box) for lines read from a picture on the page.
    """
    from app.monthly_report_content_policy import contains_price
    if not page_has_price(page_text):
        return ()
    lines = _lines(page)
    covered = set()

    def cover(line_index, word_index):
        covered.add((line_index, word_index))

    # 1. Each line that reads as a price: its money-shaped numbers, or every
    #    number in it when none is shaped like money ("Invoice total 500").
    for li, words in enumerate(lines):
        text = " ".join(word for _, word in words)
        if not contains_price(text):
            continue
        for wi in _price_indexes([word for _, word in words], [box for box, _ in words]):
            cover(li, wi)
    # 2. Every number printed under a price heading, however far down: a
    #    table's end can't be told safely, and an uncovered price would print.
    #    Only a reading with its unit after it ("80 psi") stays visible.
    for left, right, top in _column_ranges(lines):
        for li, words in enumerate(lines):
            plain, boxes = [word for _, word in words], [box for box, _ in words]
            for wi, (box, word) in enumerate(words):
                if (box[1] > top and left <= (box[0] + box[2]) / 2 <= right
                        and _DIGIT.search(word) and not _measured(plain, wi, boxes)):
                    cover(li, wi)
    # A lone currency sign takes the amount printed after it, even when a
    # table puts the amount in the next cell or on the next line.
    for li, words in enumerate(lines):
        for wi, (_, word) in enumerate(words):
            if _CURRENCY.match(word):
                # A sign whose amount can't be placed stays uncovered, so the
                # check below still sees a price and refuses the page.
                follower = _amount_after(lines, li, wi)
                if follower is not None:
                    cover(li, wi)
                    cover(*follower)
    picture_boxes = [box for text, box in ocr_lines
                     if contains_price(text) or any(_money(word) for word in text.split())]
    picture_left = [text for text, box in ocr_lines if box not in picture_boxes]

    def reading(li, wi):
        words = lines[li]
        return _measured([w for _, w in words], wi, [b for b, _ in words])

    def remaining():
        # A reading with its unit ("80.00 psi") is not a price, so it is left
        # out of the check as well as left visible.
        kept = []
        for li, words in enumerate(lines):
            left = [(wi, word) for wi, (_, word) in enumerate(words)
                    if (li, wi) not in covered and not reading(li, wi)]
            # A price line whose amounts are all covered is done: its label
            # ("Invoice total:") must not claim a number further down.
            if len(left) < len(words) and not any(_DIGIT.search(word) for _, word in left):
                continue
            kept.append(" ".join(word for _, word in left))
        return "\n".join((*kept, *picture_left))

    if page_has_price(remaining()):
        # 3. Still priced: every money-shaped number on the page but readings.
        for li, words in enumerate(lines):
            for wi, (_, word) in enumerate(words):
                if _money(word) and not reading(li, wi):
                    cover(li, wi)
    if page_has_price(remaining()):
        return None
    # Every price the page's full text shows must have been found on the page.
    found = "\n".join(" ".join(word for _, word in words) for words in lines)
    if not page_has_price("\n".join((found, *(text for text, _ in ocr_lines)))):
        return None
    # ...and each amount in it must sit under a box, not just one of them.
    hidden = Counter(_key(lines[li][wi][1]) for li, wi in covered)
    hidden.update(_key(word) for text, box in ocr_lines if box in picture_boxes
                  for word in text.split() if _DIGIT.search(word))
    if Counter(_amounts(page_text)) - hidden:
        return None
    boxes = [lines[li][wi][0] for li, wi in sorted(covered)]
    boxes.extend(picture_boxes)
    return tuple(_padded(box) for box in boxes)


def _key(word):
    """An amount's digits, for matching the page text against what is covered."""
    return re.sub(r"[^\d.]", "", word).strip(".")


def _measured(words, index, boxes=None):
    """A number followed by an engineering unit ("80.00 psi") is a reading, not money.

    With word boxes, the unit must sit right after the number: a unit in the
    next table cell ("200.00 | ft") is a unit-of-measure column, and the
    number beside it is still a price.
    """
    word = words[index]
    if re.search(r"[$€£¥]", word) or index + 1 >= len(words) or not _UNIT.match(words[index + 1]):
        return False
    if index and _CURRENCY.match(words[index - 1]):
        return False  # "$ 80.00 ..." is an amount whatever follows it
    if any(_CURRENCY.match(w.strip(".,;:()")) for w in words[index + 1:index + 4]):
        return False  # "80.00 ... USD" names its currency
    return boxes is None or boxes[index + 1][0] - boxes[index][2] <= _UNIT_GAP


def _price_indexes(words, boxes=None):
    """Which words of a priced line are its amounts."""
    money = [i for i, word in enumerate(words) if _money(word) and not _measured(words, i, boxes)]
    return money or [i for i, word in enumerate(words)
                     if _DIGIT.search(word) and not _measured(words, i, boxes)]


def _price_numbers(words):
    return [words[i] for i in _price_indexes(words)]


def _amounts(text):
    """Every amount the page's text shows as a price, one entry per printing."""
    from app.monthly_report_content_policy import contains_price
    lines = [line.split() for line in text.splitlines() if line.strip()]
    amounts = []
    for n, words in enumerate(lines):
        if contains_price(" ".join(words)):
            amounts.extend(_price_numbers(words))
        elif (n + 1 < len(lines) and not any(_DIGIT.search(word) for word in words)
              and not contains_price(" ".join(lines[n + 1]))
              and contains_price(" ".join(words) + "\n" + " ".join(lines[n + 1]))):
            # A heading or a lone currency sign whose amount is on the next line.
            amounts.extend([word for word in lines[n + 1] if _DIGIT.search(word)][:1])
    return [key for key in map(_key, amounts) if key]


def _amount_after(lines, li, wi):
    """The word that holds the amount for the currency sign at (li, wi)."""
    words = lines[li]
    if wi + 1 < len(words):
        return (li, wi + 1)
    box = words[wi][0]
    middle = (box[1] + box[3]) / 2
    beside = [(other[0], lj, wj) for lj, row in enumerate(lines) if lj != li
              for wj, (other, word) in enumerate(row)
              if other[1] <= middle <= other[3] and other[0] >= box[2] - 1 and _DIGIT.search(word)]
    if beside:
        _, lj, wj = min(beside)
        return (lj, wj)
    if li + 1 < len(lines) and lines[li + 1] and _DIGIT.search(lines[li + 1][0][1]):
        return (li + 1, 0)
    return None


def _padded(box, pad=1.5):
    x0, y0, x1, y1 = box
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def paint_boxes(pixmap, boxes, matrix):
    """Fill each page box with solid black in the raster itself.

    `matrix` maps unrotated page points onto the raster, rotation included.
    """
    import pymupdf as fitz
    for box in boxes:
        rect = (fitz.Rect(box) * matrix).irect & pixmap.irect
        if not rect.is_empty:
            pixmap.set_rect(rect, (0,) * pixmap.n)
