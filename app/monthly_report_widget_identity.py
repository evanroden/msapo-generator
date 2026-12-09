"""References that identify a block's native widgets.

A reporting-month pick re-tags carried blocks (``report-period:``), and a
period decision adds ``period-item:v1:`` or ``report-origin:`` receipts. None of
these change the rows, pictures or sources the widgets edit, so they must not
enter a widget key: a changed key remounts every field of the table in the
browser, which is the largest part of the cost of picking another month.
Source, import and reset changes still change the remaining references.
"""

PERIOD_ONLY_PREFIXES = ("report-period:", "report-origin:", "period-item:v1:")


def widget_references(block):
    return tuple(ref for ref in block.references if not ref.startswith(PERIOD_ONLY_PREFIXES))
