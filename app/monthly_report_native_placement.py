"""Reserve a place for each report part that a saved design has none for.

A saved design is an earlier report, so it only shows where that report's own
parts went. A part it never had goes where the approved section order puts it:
after what comes before it, otherwise ahead of what comes after it.

Places are reserved before anything is written. Replacing a picture takes its
old frame out of the document, and content put beside that frame afterwards
would be missing from the finished file without any error.
"""
from collections import defaultdict

from docx.oxml import OxmlElement
from docx.oxml.ns import qn

LABEL, TEXT, TABLE, PICTURE = range(-1, 3)  # The printed order inside one part.

# Fixed lines in the company's designs, and the part each one introduces.
_INTRODUCES = {
    "work order status": "work_orders", "pm status": "work_orders",
    "activity summary": "activity_summary", "improvement highlights and pics": "improvements",
    "rate trend": "utility_analysis", "thermal services requirements and capacity": "thermal_capacity",
    "client services calls": "service_calls", "issues identified": "equipment_issues",
    "training provided": "training_summary", "rejected quotes": "proposals", "pending quotes": "proposals",
    "contract asset end of useful life schedule": "end_of_life",
}


def _text(node):
    return "".join(item.text or "" for item in node.iter(qn("w:t"))).strip()


def _boundary(node):
    return node.find(".//" + qn("w:sectPr"))


def _starts_page(node):
    return (any(br.get(qn("w:type")) == "page" for br in node.iter(qn("w:br")))
            or any(flag.get(qn("w:val"), "1").lower() not in {"0", "false", "off"}
                   for flag in node.iter(qn("w:pageBreakBefore"))))


class PartPlaces:
    """Where each part of each section is, or will be, in this one document."""

    def __init__(self, page_plan, section_ends, sections):
        self.page_plan, self.body, self.section_ends = page_plan, page_plan.body, section_ends
        self.order = {part.key: (section.key, index)
                      for section in sections for index, part in enumerate(section.blocks)}
        self.known = defaultdict(list)  # section: [(element, (part, kind))]
        self.reserved = {}

    def add_last(self, key, section):
        """A part the section order does not list prints after those it does."""
        self.order[key] = (section, 1 + max((index for owner, index in self.order.values() if owner == section), default=-1))

    def holds(self, element, section, key, kind):
        """Record that the design itself holds this part here."""
        owner, index = self.order.get(key, ("", 0))
        if owner == section:
            self.known[section].append((element, (index, kind)))

    def holds_label(self, element, section):
        key = _INTRODUCES.get(_text(element).casefold())
        if key is not None:
            self.holds(element, section, key, LABEL)

    def reserve(self, key, kind):
        """Hold this part's place until its reviewed content is written there."""
        section, part = self.order[key]
        rank = (part, kind)
        at = {node: index for index, node in enumerate(self.body)}
        known = sorted(((at[node], other, node) for node, other in self.known[section] if node in at),
                       key=lambda entry: entry[0])
        earlier = [entry for entry in known if entry[1] <= rank]
        later = [entry for entry in known if entry[1] > rank]
        # The part's own label, text or pictures say more than its neighbours.
        own_earlier = [entry for entry in earlier if entry[1][0] == part]
        own_later = [entry for entry in later if entry[1][0] == part]
        marker = OxmlElement("w:p")
        self.page_plan.placeholders.add(marker)
        if own_earlier:
            self._after(own_earlier[-1][2], marker)
        elif own_later:
            self._before(own_later[0][2], marker, section)
        elif earlier and later and earlier[-1][0] > later[0][0]:
            # This design prints its parts in another order. Follow the part
            # that comes immediately before this one in the approved order.
            self._after(max(earlier, key=lambda entry: (entry[1], entry[0]))[2], marker)
        elif later and (not earlier or _boundary(earlier[-1][2]) is not None):
            self._before(later[0][2], marker, section)
        elif earlier:
            self._after(earlier[-1][2], marker)
        else:
            self._at_end(section, marker)
        self.page_plan.logical_owner[marker] = section
        self.known[section].append((marker, rank))
        self.reserved[key, kind] = marker

    def at(self, key, kind):
        return self.reserved.get((key, kind))

    def release(self):
        """The reservations are never part of the finished document."""
        for marker in self.reserved.values():
            if marker.getparent() is not None:
                marker.getparent().remove(marker)
        self.reserved.clear()

    def _after(self, node, marker):
        if _boundary(node) is not None:
            self.page_plan.close_after(node)
        node.addnext(marker)
        self.page_plan.assigned(marker, node)

    def _before(self, node, marker, section):
        """Stay ahead of a line that introduces the following part."""
        ranked = {element for element, _ in self.known[section]}
        previous = node.getprevious()
        while (previous is not None and previous.tag == qn("w:p") and previous not in ranked
               and previous not in self.page_plan.headings
               and self.page_plan.logical_owner.get(previous) == section
               and _text(previous) and _boundary(previous) is None and not _starts_page(node)):
            node, previous = previous, previous.getprevious()
        node.addprevious(marker)
        self.page_plan.assigned(marker, node)

    def _at_end(self, section, marker):
        """Nothing in this section says more than where it starts and stops."""
        end = self.section_ends[section]
        if self.page_plan.only_divider(section, end):
            before = self.page_plan.open_pages(section, end)
            before.addprevious(marker)
            self.page_plan.assigned(marker, before)
        elif end in self.page_plan.headings:
            self._after(end, marker)  # A section with only a heading: stay in it.
        else:
            end.addprevious(marker)
            self.page_plan.assigned(marker, end)
