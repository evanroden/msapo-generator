"""Which organization page a picture is, read only from the words printed with it.

A report names its organization chart, outage procedures and contact page beside,
above or below each picture, and this tool's own reports repeat the name in the
picture's alternative text. Order and size never decide, and words that fit two
readings leave the choice to the person.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import pairwise
import re
from typing import NamedTuple

from app.monthly_report_content_policy import contains_price

WORKFLOW_PICTURES = ("business_hours_workflow", "after_hours_workflow")
ORGANIZATION_PICTURES = ("org_chart", *WORKFLOW_PICTURES, "contact_matrix")
# Written into every report this tool makes, and read back when one is uploaded.
PICTURE_LABELS = {
    "org_chart": "Organization chart for this report",
    "business_hours_workflow": "Business-hours workflow diagram for this contract",
    "after_hours_workflow": "After-hours workflow diagram for this contract",
    "contact_matrix": "Contact list for this report",
}
CONTACTS_HEADING = "Facility contacts"  # Printed above the contact page by the built-in design.
# Appendix diagrams often sit outside every recognized section.
_APPENDIX = ("", "cover", "other", "unmatched")

_NIGHT = re.compile(r"\b(?:after|non|off|outside(?: ?of)?) ?(?:the |our )?(?:(?:normal|regular|standard) ?)?"
                    r"(?:(?:business|working|work|office|operating) ?)?hours?\b")
# These name hours only beside an outage or procedure: "Office hours are 8 to 5" names no diagram.
_OTHER_DAY = re.compile(r"\b(?:normal|regular|standard|working|office|operating) ?(?:working |operating )?hours?\b"
                        r"|\b(?:business|normal|regular|day)(?: and| or)? ?\||\bday(?: and| or)? nights?\b")
_OTHER_NIGHT = re.compile(r"\b(?:nights?|night ?time|overnight|weekends?)\b")
_DOCUMENT = re.compile(r"\b(?:workflows?|procedures?|protocols?|process|plans?|flow ?charts?)\b")
_EVENT = re.compile(r"\b(?:outages?|shut ?downs?|critical events?)\b")
_CHART = re.compile(r"\b(?:org|organi[sz]ation(?:al)?|team|staff(?:ing)?|personnel|reporting) ?(?:charts?|structure)\b"
                    r"|\borgani[sz]ation(?:al chart)? and reporting lines\b")
_CONTACTS = re.compile(r"\bcontacts\b|\b(?:contact|phone|telephone) (?:matrix|directory|list|roster|sheet|information|numbers)\b")
# A title names a page. These words belong to sentences, instructions or superseded pages.
_NOT_A_TITLE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|has|have|had|will|shall|should|must|can|please|see|refer|call|notify|insert|replace"
    r"|add|not|former|previous|prior|old|outdated|obsolete|superseded|expired|draft|sample|example|template|placeholder|tbd"
    r"|missing|photos?|photographs?|pictures?|above|below|attached)\b")
_HOUR_WORDS = frozenset("after and business daytime hour hours non normal of off office or operating outside regular "
                        "standard working".split())
_PLAIN = _HOUR_WORDS | frozenset(
    "a account all an appendix approved at building by campus client company contract critical current customer day diagram "
    "diagrams down effective electrical emergency event events exhibit facilities facility figure final flow for from hospital "
    "in key maintenance management mechanical monthly night on onsite operations organisation organization organizational our "
    "page part per plant regional repair repairs report reporting response rev revised revision schematic section service "
    "services shut site sites staff support team the this to updated version with your".split())


def letters(text):
    return re.sub(r"[^a-z]", "", str(text).casefold())


def _words(text):
    return " ".join(re.findall(r"[a-z]+", str(text).casefold()))


def named_hours(text):
    """(business hours, after hours). "Non-business hours" is not business hours."""
    words = _words(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text)))
    rest = _NIGHT.sub("|", words)
    compact = rest.replace(" ", "")
    night = "|" in rest or "afterhours" in compact
    day = any(name in compact.replace("afterhours", "") for name in ("businesshour", "daytime"))
    if night or _DOCUMENT.search(words) or _EVENT.search(words):
        day, night = day or bool(_OTHER_DAY.search(rest)), night or bool(_OTHER_NIGHT.search(rest))
    return day, night


def names_procedure(text):
    return bool(_DOCUMENT.search(_words(text)) or _EVENT.search(_words(text)))


def _procedures(text):
    """The outage procedures this wording names. Two need a choice."""
    hours, compact = named_hours(text), letters(text)
    if any(hours):
        return tuple(slot for slot, named in zip(WORKFLOW_PICTURES, hours) if named)
    # Pages are often titled "Outage (Shut-Down) Plan" or "Critical Events Protocol".
    if "criticaleventsprotocol" in compact and ("outageplan" in compact or "shutdownplan" in compact):
        return WORKFLOW_PICTURES
    if "criticalevent" in compact:
        return ("after_hours_workflow",)
    return ("business_hours_workflow",) if "shutdown" in compact or "outage" in compact else ()


def title_pages(text):
    """The organization pages a short title names, or nothing. Two need a choice.

    Every word has to belong in a title: a plain one, or a capitalized name such
    as the site's. A sentence that mentions a chart or a contact list names nothing.
    """
    line, plain = " ".join(str(text).split()).rstrip(" .:"), _words(text)
    if (not plain or len(line) > 100 or re.search(r"[.!?;,]\s+[a-z]|[!?;]", line)
            or _NOT_A_TITLE.search(plain) or contains_price(line)):
        return ()
    chart, contacts, document, event = found = [
        [match.group() for match in pattern.finditer(plain)] for pattern in (_CHART, _CONTACTS, _DOCUMENT, _EVENT)]
    known = _PLAIN | {word for matches in found for match in matches for word in match.split()}
    if any(word[0].islower() and word not in known for word in re.findall(r"[^\W\d_]+", line)):
        return ()
    if chart or contacts:
        # "Organizational chart and outage procedures" titles a whole section.
        return () if document or chart and event else (
            ("org_chart",) * bool(chart) + ("contact_matrix",) * bool(contacts))
    if re.search(r"\borgani[sz]ation", plain):
        return ()
    return _procedures(line) if document or event or set(plain.split()) <= _HOUR_WORDS else ()


def picture_pages(text, section="organization"):
    """The organization pages the wording beside a picture names, however it is put."""
    pages = title_pages(text)
    if section != "organization" and section not in _APPENDIX:
        # Elsewhere such words describe work: an after-hours repair photo is not
        # the after-hours procedure. Only a page's own title counts.
        return pages if (pages == ("contact_matrix",) and section != "subcontractors"
                         or set(pages) <= set(WORKFLOW_PICTURES) and _DOCUMENT.search(_words(text))) else ()
    if pages:
        return pages
    procedures = _procedures(text)
    if "contact" in letters(text) and not any(named_hours(text)):
        return ("org_chart", "contact_matrix") if _CHART.search(_words(text)) else ("contact_matrix",)
    return procedures


def one_page(pages):
    """The page to suggest: "" when the words name more than one, None when none."""
    return None if not pages else pages[0] if len(pages) == 1 else ""


def names_diagram(heading):
    """"WORKFLOW 1: Repairs and Outages Business Hours" is a diagram's title in any style.

    Every other recognized heading titles a section. It covers all the pictures
    under it and names none of them.
    """
    return any(named_hours(heading)) or bool("workflow" in letters(heading) and "organi" not in letters(heading)
                                             and _procedures(heading))


class _Line(NamedTuple):
    """What one Word paragraph or table holds."""
    items: tuple
    heading: bool = False
    title: tuple = ()  # the pages this line names, when it holds nothing but a title

    @property
    def text(self):
        return next((item for item in reversed(self.items) if item.kind == "text"), None)

    @property
    def pictures(self):
        return tuple(item for item in self.items if item.kind == "image")

    @property
    def id(self):
        return self.items[0].id

    @property
    def section(self):
        return self.items[0].word_section

    @property
    def organization(self):
        return self.items[0].section == "organization"

    @property
    def lone_picture(self):
        return len(self.items) == 1 and bool(self.pictures) and not _other_use(self.pictures[0])


def _other_use(picture):
    return (picture.suggested_slot in ("brand_logo", "client_logo") or picture.suggested_slot.startswith("divider_")
            or picture.image_role not in ("", *ORGANIZATION_PICTURES))


def _lines(items):
    from app.monthly_report_import import _heading
    from app.monthly_report_sections import small_artwork

    groups = defaultdict(list)
    for item in items:
        if (item.part == "word/document.xml" and item.position and item.kind != "native_layout"
                and item.section in ("", "cover", "other", "organization")
                and not (item.kind == "text" and not item.text.strip()) and not small_artwork(item)):
            groups[(item.word_section, item.position)].append(item)
    lines = []
    for group in groups.values():
        # Shapes drawn over a picture belong to it. On its own, a drawing this tool
        # cannot read is a picture without words; its labels are not its title.
        drawing = next((item for item in group if item.kind == "unsupported"), None)
        group = [item for item in group if item.kind != "unsupported"]
        if drawing is not None and not any(item.kind == "image" for item in group):
            group.append(replace(drawing, kind="image", text="", suggested_slot=""))
        line = _Line(tuple(group))
        heading = line.text is not None and not names_diagram(line.text.text) and (
            line.text.note == "Native section heading" or _heading(line.text.text) is not None)
        alone = len(group) == 1 and line.text is not None and line.organization and not heading
        lines.append(line._replace(heading=heading, title=title_pages(line.text.text) if alone else ()))
    return lines


class PictureTitles(NamedTuple):
    pages: dict     # picture: the pages its words name; more than one needs a choice
    owners: dict    # title line: the picture or table it names
    captions: dict  # picture or table: (its title line, the pages that line names)
    untimed: set = frozenset()  # pictures whose words name an outage procedure, but not its hours

    @property
    def roles(self):
        return {picture: one_page(pages) for picture, pages in self.pages.items()}

    def left_open(self, picture):
        """The pages these words leave to choose from: every one when they name none."""
        pages = self.pages.get(picture, ORGANIZATION_PICTURES)
        return WORKFLOW_PICTURES if picture in self.untimed else pages if len(pages) > 1 else ()

    def caption(self, owner, slot):
        """The title line to print with this picture or table, if it titles the page it is used as."""
        title, pages = self.captions.get(owner, (None, ()))
        # An approved contact page can stand in for a chart the layout asks for, under its own title.
        return title if slot in pages or slot == "org_chart" and pages == ("contact_matrix",) else None


def read_titles(items):
    """Pair each organization picture with the words that name it."""
    lines, found = _lines(items), PictureTitles({}, {}, {}, set())
    beside = set()  # pictures named by words in their own paragraph or table cell

    def ask(picture, *pages, words):
        found.pages[picture.id] = tuple(page for page in ORGANIZATION_PICTURES if page in pages)
        timed = picture.image_role or set(pages) - set(WORKFLOW_PICTURES) or any(any(named_hours(text)) for text in words)
        (found.untimed.discard if timed else found.untimed.add)(picture.id)

    def own(title, owner, pages):
        found.owners[title.id] = owner.id
        if owner.id not in beside:
            found.captions[owner.id] = (title, pages)

    for line in lines:
        for picture in line.pictures:
            if _other_use(picture):
                continue
            words = picture.text.strip() or (line.text.text if line.text is not None else "")
            pages = picture_pages(words)
            if not line.organization and not set(pages) <= set(WORKFLOW_PICTURES):
                pages = ()  # Outside the organization section, only a procedure is recognized by its words.
            if pages and set(pages) <= set(WORKFLOW_PICTURES) and len(line.pictures) > 1 and not picture.text.strip():
                pages = WORKFLOW_PICTURES  # One title over several pictures names none of them.
            if pages:
                if line.organization and len(line.items) == 2 and line.text is not None and title_pages(words):
                    own(line.text, picture, pages)
                beside.add(picture.id)
            # This tool's own label is exact, unless the visible words disagree with it.
            if pages or picture.image_role:
                ask(picture, *pages, *filter(None, (picture.image_role,)), words=(words,))

    # A title next to a picture already known to be that page is its caption.
    for first, second in pairwise(lines):
        for title, near in ((first, second), (second, first)):
            if (title.title and title.id not in found.owners and len(near.pictures) == 1
                    and first.section == second.section
                    and found.pages.get(near.pictures[0].id) == title.title):
                own(title.text, near.pictures[0], title.title)

    def settle(start, stop):
        """Read one alternating run of titles and pictures, lines[start:stop].

        Titles stand above their pictures unless only "below" explains the run:
        every picture has one, and nothing after the last could be what it names.
        """
        run, after = lines[start:stop], lines[stop] if stop < len(lines) else None
        pictures = [line for line in run if line.pictures]
        together = [(a, b) for a, b in pairwise(run) if a.section == b.section]
        above = [(a, b) for a, b in together if a.title]
        below = [(b, a) for a, b in together if b.title]
        claimed = after is not None and after.organization and not (
            after.title or after.heading or after.pictures and after.pictures[0].id in found.pages)
        fits_above = bool(pictures) and len(above) == len(pictures)
        fits_below = bool(pictures) and len(below) == len(pictures) and not claimed
        if fits_above and fits_below:
            for (first, line), (second, _) in zip(above, below):
                ask(line.pictures[0], *first.title, *second.title, words=(first.text.text, second.text.text))
                if first.title == second.title:
                    own(first.text, line.pictures[0], first.title)
                    own(second.text, line.pictures[0], second.title)
            return
        section_title = title_pages(lines[start - 1].text.text) if start and lines[start - 1].heading else ()
        for title, line in below if fits_below else above:
            ask(line.pictures[0], *title.title, words=(title.text.text,))
            if fits_below and len(run) == 2 and section_title and section_title != title.title:
                # The section's title and the line below disagree.
                ask(line.pictures[0], *title.title, *section_title, words=(title.text.text, lines[start - 1].text.text))
            own(title.text, line.pictures[0], title.title)

    start = None
    for index, line in enumerate((*lines, None)):
        open_line = line is not None and line.organization and (
            line.title and line.id not in found.owners or line.lone_picture and line.id not in found.pages)
        if start is not None and (not open_line or bool(line.title) == bool(lines[index - 1].title)):
            settle(start, index)
            start = None
        if open_line and start is None:
            start = index

    for index, line in enumerate(lines):
        before = lines[index - 1] if index and lines[index - 1].section == line.section else None
        after = lines[index + 1] if index + 1 < len(lines) and lines[index + 1].section == line.section else None
        if line.title and line.id not in found.owners:
            if line.title == ("contact_matrix",) and after is not None and [i.kind for i in after.items] == ["table"]:
                own(line.text, after.items[0], line.title)
                continue
            # The visible title and this tool's hidden label disagree.
            labelled = [near for near in (after, before) if near is not None and near.lone_picture
                        and near.pictures[0].image_role and (near is after or after is None or after.title or after.heading)]
            if labelled:
                picture = labelled[0].pictures[0]
                ask(picture, picture.image_role, *line.title, words=(line.text.text,))
                own(line.text, picture, line.title)
        # Any wording directly above still names an outage procedure.
        if (before is None or before.pictures or before.text is None or before.heading or line.text is not None
                or line.items[0].position - before.items[0].position > 1):
            continue
        for picture in line.pictures:
            pages = _procedures(before.text.text)
            if pages and picture.id not in found.pages and not _other_use(picture):
                ask(picture, *(pages if len(line.pictures) == 1 else WORKFLOW_PICTURES), words=(before.text.text,))
    return found


def keep_titles(plan, titles, saved=None):
    """Print each selected picture's title below it as its caption, and a table's above it."""
    for owner in tuple(plan["selected"]):
        slot = plan["destinations"].get(owner, "")
        title = titles.caption(owner, slot)
        if title is not None and title.id not in plan["selected"]:
            plan["selected"].insert(plan["selected"].index(owner) + (owner in titles.pages), title.id)
            plan["destinations"][title.id] = slot
            plan["texts"].setdefault(title.id, (saved or {}).get(title.id, title.text))
