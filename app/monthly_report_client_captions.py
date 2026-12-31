"""Keep internal source labels off client report pages (#1780 item 2).

An attached source page gets an automatic caption such as
"vendor-report.pdf · page/item 2" so the editor can tell pages apart. It is a
working label, not report wording: the hand-made reports print no file names.
Only that exact automatic form is hidden, in a render-only view; a caption the
user typed is printed as before, and the saved draft keeps every caption.
"""
from __future__ import annotations

import re
from dataclasses import replace

_AUTO_CAPTION = re.compile(r".+ · page/item \d+")


def is_source_page_label(caption) -> bool:
    return isinstance(caption, str) and _AUTO_CAPTION.fullmatch(caption.strip()) is not None


def hide_source_page_labels(draft):
    """A render view whose automatic file-name captions print as no caption."""
    blocks, changed = [], False
    for block in draft.blocks:
        captions = tuple("" if is_source_page_label(caption) else caption for caption in block.asset_captions)
        if captions != tuple(block.asset_captions):
            # Picture approval is bound to the caption. A page that was
            # approved keeps its approval in this view, so layout checks that
            # ask whether a page was reviewed answer as they did before.
            from app.monthly_report_asset_review import asset_fingerprint, asset_reviewed
            reviewed = [index for index in range(len(block.asset_hashes)) if asset_reviewed(block, index)]
            block = replace(block, asset_captions=captions)
            block = replace(block, client_asset_reviews=tuple(dict.fromkeys((
                *block.client_asset_reviews, *(asset_fingerprint(block, index) for index in reviewed)))))
            changed = True
        blocks.append(block)
    return replace(draft, blocks=tuple(blocks)) if changed else draft
