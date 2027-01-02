"""Client-facing content gates. Original evidence is never edited or deleted."""

from bisect import bisect_right
import hashlib
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from app.monthly_report_water_signed_measurement import WATER_MEASUREMENT_LABEL

if TYPE_CHECKING:
    from app.monthly_report_model import BlockSpec, ResolvedBlock


_CURRENCIES = r"USD|CAD|EUR|GBP|CHF|AUD|NZD|JPY|CNY|HKD|SGD|SEK|NOK|DKK|INR|ILS|AED|SAR|MXN|ZAR|BRL|KRW"
_CURRENCY_SYMBOLS = r"[$€£¥₹₪₩₽₺₴₦₱฿₫]"
_MONEY = re.compile(
    rf"(?:{_CURRENCY_SYMBOLS}\s*(?:~\s*)?(?:\(\s*)?(?:~\s*)?[-+]?\d|"
    rf"\b(?:{_CURRENCIES})\b[\s():]*(?:~\s*)?(?:\(\s*)?(?:~\s*)?[-+]?\d|"
    rf"\d[\d,.]*(?:\s*\))?(?:\s*[kmb])?(?:\s*\))?\s*(?:{_CURRENCY_SYMBOLS}|(?:{_CURRENCIES}|dollars?)\b))", re.I)
_PRICE_LABEL = re.compile(
    r"\b(?:unit\s+price|pricing|prices?|costs?|(?:hourly|billing|labor|labour)\s+rates?|"
    r"subtotal|(?:grand|invoice|proposal|quote|project)\s+total|total\s+(?:amount|charges?|due)|"
    r"invoice\s+balance|balance\s+due|amount(?:\s+(?:due|quoted))?|labor\s+charges?|material\s+charges?|sales\s+tax|"
    r"(?:quoted|quotation|invoice|proposal|quote)\s+amount|(?:project|proposal|quote)\s+(?:budget|fee)|"
    r"budget|fees?|quotations?|quote[ds]?|estimated\s+(?:repair|replacement)|estimates?|est\.?|"
    r"NTE|not[\s-]+to[\s-]+exceed)(?!\w)", re.I)
_NON_MONEY_LABEL_DETAIL = re.compile(
    r"^(?:(?:effective|free)\b|(?:no\.?|number|ref\.?|reference|identifier|id|date|status|"
    r"decision|expiry|expiration|duration|time|completion)\b|#)", re.I)
_QUANTITY_LABEL_DETAIL = re.compile(
    r"^(?:"
    r"(?:of\s+)?(?:the\s+)?(?:number|count|quantity)\s+of\b|"
    r"(?:of\s+)?(?:refrigerant|water|fuel|energy|chemicals?|flow|pressure)\b|"
    r"(?:in\s+)?(?:hours?|days?|months?|years?)\b)", re.I)
_REFERENCE_LABEL = re.compile(r"quotations?|quote[ds]?|estimates?|est\.?", re.I)
_QUANTITY_LABEL = re.compile(
    r"quotations?|quote[ds]?|estimates?|est\.?|estimated\s+(?:repair|replacement)|amount|"
    r"NTE|not[\s-]+to[\s-]+exceed", re.I)
_LEADING_REFERENCE_METADATA = re.compile(
    r"\b(?:date|reference|ref\.?|identifier|id|(?:number|count|quantity)\s+of)\s*$", re.I)
_REFERENCE_METADATA = re.compile(r"^(?:received|requested|submitted)\b", re.I)
# Approximation and parentheses do not change a value's financial context.
# Consume each complete range endpoint before checking its trailing units.
# Keep the earlier extracted forms (3.2)k and unmatched (3200 recognized too.
# Bind whitespace to its token so a missing amount cannot repartition a long
# extracted gap between this matcher and the preceding label separators.
_NUMBER = (r"(?:~\s*)?(?:\(\s*)?(?:~\s*)?[-+]?\d[\d,]*(?:\.\d+)?"
           r"(?:\s*\))?(?:\s*[kmb](?!\w))?(?:\s*\))?")
_AMOUNT_VALUE = _NUMBER + r"(?:\s*(?:[-–—]|\bto\b)\s*" + _NUMBER + r")?"
# Do not backtrack to the first number of a date or technical range, nor stop
# inside a closing parenthesis before the following unit.
_NUMERIC_CONTINUATION = r"\s*(?:[/–—-]|\bto\b)\s*(?:~\s*)?(?:\(\s*)?(?:~\s*)?[-+]?\d"
_AMOUNT_END = r"(?!\w|\s*\)|" + _NUMERIC_CONTINUATION + r"|\.\d)"
# The leading matcher and each optional word already consume their separators.
_AMOUNT_AFTER_LABEL = re.compile(
    r"^[\s:=,–—-]*(?:(?:is|was|are|were|of|at|to|from|for|repair|repairs|replace|replacement|"
    r"reduced|increased|decreased|estimated|approximately|about|up|not|more|than|emergency|"
    r"including|labor|labour|materials?|parts|revised|limit|total|and|tax(?:es)?|remains)\b[\s:=,–—-]*)*"
    r"(?P<amount>" + _AMOUNT_VALUE + r")" + _AMOUNT_END, re.I)
_AMOUNT_AFTER_PROSE = re.compile(
    # A bounded phrase may identify the vendor or scope. Require an explicit
    # value assignment after it; an arbitrary asset number is not an amount.
    r"^(?:(?![.;](?:\s|$)).){1,160}?(?:[:=–—]\s*|\s(?:is|was|are|were|totals?|totaled|at|to|for)\s+)"
    r"(?P<amount>" + _AMOUNT_VALUE + r")" + _AMOUNT_END, re.I)
_PRICE_PERIOD_PREFIX = re.compile(
    r"^\s*(?:for|in)\s+(?:(?:calendar|fiscal)\s+year\s+|FY\s*)?"
    r"(?:~\s*)?(?:\(\s*)?(?:~\s*)?(?:19|20|21)\d{2}(?:\s*\))?"
    r"(?:\s*[-–—/]\s*(?:~\s*)?(?:\(\s*)?(?:~\s*)?(?:19|20|21)\d{2})?(?:\s*\))?"
    r"(?![\d,.]|" + _NUMERIC_CONTINUATION + r"|\s*[kmb](?!\w))"
    r"(?=\s|[:=–—-]|$)[\s:=–—-]*", re.I)
_TECHNICAL_VALUE_SUFFIX = re.compile(
    r"^\s*(?:%|percent\b|(?:psi|psig|psia|gpm|rpm|cfm|kw|kwh|mw|mwh|hp|btu|tons?|tonnes?|"
    r"gallons?|liters?|litres?|lb|lbs|kg|hours?|hrs?|minutes?|mins?|seconds?|secs?|days?|weeks?|"
    r"months?|years?|deg|degrees?|V|volts?|(?-i:A)|amps?|amperes?|F|C|Hz|kHz|bar|kPa|Pa|mm|cm|m|"
    r"m3|L|g|uS/cm|phases?|starts?|cycles?|stops?|attempts?|pumps?|fans?|repairs?|events?)\b|°)", re.I)
_TECHNICAL_HEADING_DETAIL = re.compile(
    r"^(?:hours?|hrs?|days?|weeks?|months?|years?|kg|lb|lbs|g|gallons?|liters?|litres?|"
    r"gpm|cfm|psi|kPa|bar|V|(?-i:A)|F|C|kW|kWh|tons?|m3|L)\b", re.I)
# Exact power-unit headings also occur in electrical-load reports.
# Rates, energy units and extra financial words do not match this proof.
_ENGINEERING_LOAD_ESTIMATE = re.compile(
    r"(?:est\.?|estimates?)\s+peak\s*coincident\s*load\s*\(\s*(?:tons?|MBH|W|kW|MW)\s*\)", re.I)
# Dates, times, years and identifiers such as V-1250.00 are not amounts.
_PLAIN_AMOUNT = re.compile(
    r"(?:(?<![\w.,/])(?<!\w-)(?<!\d:)(?:\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+\.\d{2})|"
    r"\b(?:total(?:s|ed)?|payments?|paid|credit(?:s|ed)?|owed)\b[\s:=]*(?:(?:is|was|of)\s+)?"
    r"(?!(?:19|20|21)\d{2}\b)\d{3,})(?![\w/]|[.,-]?\d)", re.I)
_LEGAL_TERMS = ("terms and conditions", "limitation of liability", "indemnif", "governing law", "entire agreement", "waiver", "arbitration", "force majeure", "consequential damages", "jurisdiction", "severability", "warranty disclaimer")



# This projection is for *new, extractive* technical suggestions/reader input,
# never for author-edited report text, immutable source records or page images.
# Native/raster source-page inclusion keeps the separate full-page safety veto.
_SOURCE_CLAUSES = re.compile(r";\s*|(?<=[.!?])\s+(?=[A-Z])")
_SOURCE_CONTACT = re.compile(
    r"\b(?:contact|phone|telephone|mobile|fax|e-?mail|email|attn|attention|"
    r"prepared\s+by)\s*[:=]|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b|"
    r"(?:\+?1[-. ]?)?(?:\(\d{3}\)|\d{3})[-. ]\d{3}[-. ]\d{4}\b|"
    r"\b(?:technician|engineer|operator|reported\s+by|performed\s+by)\s+"
    r"(?-i:[A-Z][a-z]+\s+[A-Z][a-z]+)\b", re.I)
_SOURCE_PHONE = re.compile(
    r"(?:\+?1[-. ]?)?(?:\(\d{3}\)|\d{3})[-. ]\d{3}[-. ]\d{4}\b", re.I)
# A phone-shaped substring in an explicitly identified equipment/CMMS number
# is not a contact. Match the immediately adjacent technical label only.
_SOURCE_TECHNICAL_ID = re.compile(
    r"(?i)\b(?:asset(?:\s+(?:serial|number|no\.?|id))?|serial|"
    r"model|tag|identifier|part|work\s+order|job)"
    r"(?:\s+(?:number|no\.?|id))?\s*[:#]?\s*"
    r"(?:[A-Za-z][A-Za-z0-9/_-]{0,63}[-_/])?$")

_SOURCE_BARE_NUMBER = re.compile(r"^\s*" + _AMOUNT_VALUE + r"\s*$", re.I)
# An unqualified Total/amount row cannot be assumed to be a work count.
_SOURCE_UNQUALIFIED_TOTAL = re.compile(
    r"^(?:grand\s+)?total\s*[:=]?\s+" + _AMOUNT_VALUE + r"\s*$", re.I)


def contains_private_contact(text: str) -> bool:
    """Recognize explicit private contact fields, addresses and phone forms."""
    for match in _SOURCE_CONTACT.finditer(text):
        if (_SOURCE_PHONE.fullmatch(match.group())
                and _SOURCE_TECHNICAL_ID.search(text[max(0, match.start() - 100):match.start()])):
            continue
        words = match.group().split()
        # Title-cased equipment heading, not a person ("Valve Operator
        # Motor Failed"); helpers are defined with the operator field below.
        if (words and words[0].casefold() == "operator"
                and _equipment_qualified_operator(text, match.start())
                and {w.casefold() for w in words[1:]}
                & _TECHNICAL_OPERATOR_VALUE):
            continue
        return True
    return False


_BOILERPLATE = re.compile(
    r"\b(?:disclaimer|terms and conditions|limitation of liability|indemnif\w*|"
    r"governing law|entire agreement|warranty disclaimer|no warranty|"
    r"does not guarantee|for information(?:al)? (?:purposes )?only|"
    r"confidentiality notice|this (?:report|document) is provided)\b", re.I)
_PRIVATE_DETAIL = re.compile(
    r"(?i:\b(?:technician|service technician|engineer|inspector|"
    r"reported by|performed by|prepared by|signed by|signature)\s*[:=]"
    r"|\bP\.?\s?O\.?\s+Box\s+\d+\b)"
    r"|,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")
_STREET_ADDRESS = re.compile(
    r"\b(?P<number>\d{1,6})\s+"
    r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\s+"
    r"(?P<suffix>Street|Avenue|Road|Boulevard|Drive|Lane|Court|Place|"
    r"Highway|Parkway)\b")
# "Drive" is also equipment: a variable frequency/speed, belt, chain,
# gear, servo, direct, fan or motor drive, or one named by its equipment
# tag ("AHU-1 Supply Fan Drive", "Pump 1 Variable Speed Drive"), is work
# evidence, not a street address (#1812). An explicit mailing context or
# a following city/state keeps even a technical-sounding name private.
_TECHNICAL_DRIVE_WORDS = frozenset({
    "belt", "chain", "direct", "fan", "frequency", "gear", "motor",
    "servo", "speed", "variable",
})
_EQUIPMENT_TAG_WORDS = frozenset({
    "ahu", "blower", "boiler", "breaker", "chiller", "compressor",
    "condenser", "damper", "evaporator", "fan", "fcu", "generator",
    "handler", "motor", "pump", "rtu", "tower", "transformer", "valve",
    "vav",
})
_MAILING_CONTEXT = re.compile(
    r"\b(?:address|mailing)\b[^;\n]{0,30}$"
    r"|\b(?:send|ship|deliver)(?:\s+\w+){0,3}?\s+to\s*:?\s*$"
    r"|\blocated\s+at\s*$", re.I)
_CITY_STATE_AFTER = re.compile(
    r"\s*,\s*(?:[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s*,\s*)?[A-Z]{2}"
    r"(?:\s+\d{5}(?:-\d{4})?)?\b")


def _street_address_is_private(text: str, match) -> bool:
    if match.group("suffix") != "Drive":
        return True
    name_words = [word.casefold() for word in match.group("name").split()]
    technical = name_words[-1] in _TECHNICAL_DRIVE_WORDS
    if not technical:
        # The number is an equipment tag, not a house number, when an
        # equipment name or tag immediately precedes it ("Pump 1 ...",
        # "AHU-1 ...").
        tag = re.search(r"([A-Za-z]+)[-\s]*$", text[:match.start()])
        technical = bool(tag and tag[1].casefold() in _EQUIPMENT_TAG_WORDS)
    if not technical:
        return True
    before = re.split(r"[;\n]", text[:match.start()])[-1]
    return bool(_MAILING_CONTEXT.search(before)
                or _CITY_STATE_AFTER.match(text[match.end():]))


# "Address:" is a personal mailing/street field, but a device or network
# address (BACnet/Modbus/IP/MAC/controller...) is legitimate maintenance
# evidence: "The controller BACnet address: 42 was corrected" must survive
# (#1812). Only the immediately qualifying word decides; a street-shaped
# value stays private under any label via the street-address check above.
_ADDRESS_FIELD = re.compile(
    r"(?i)(?:\b(?P<qualifier>[A-Za-z][A-Za-z0-9]*)\s+)?\baddress\s*[:=]")
_TECHNICAL_ADDRESS_QUALIFIERS = frozenset({
    "bacnet", "bus", "controller", "device", "ethernet", "fieldbus", "ip",
    "ipv4", "ipv6", "mac", "modbus", "network", "node", "register",
    "slave", "station",
})
# "Operator" is also an equipment label (valve/door/damper operator): only a
# personal operator field is private. A bare "Operator:" stays private unless
# its value is plainly a technical predicate/status, and an equipment label
# stays technical unless its value is a person's name.
_OPERATOR_FIELD = re.compile(r"(?i)\boperators?(?P<name>\s+name)?\s*[:=]")
_EQUIPMENT_OPERATOR_QUALIFIERS = frozenset({
    "actuator", "automatic", "belt", "boiler", "breaker", "chain", "chiller",
    "compressor", "conveyor", "crane", "cylinder", "damper", "dock", "door",
    "drive", "electric", "elevator", "fan", "gate", "gear", "handler",
    "hoist", "hydraulic", "lift", "louver", "louvre", "mechanical", "motor",
    "overhead", "piston", "pneumatic", "pump", "relay", "rolling", "screw",
    "shutter", "sliding", "solenoid", "starter", "switch", "valve", "vent",
    "window",
})
_TECHNICAL_OPERATOR_VALUE = frozenset({
    "above", "abnormal", "actuator", "adjusted", "adjustment", "all",
    "assembly", "automatic", "awaiting", "below", "belt", "both", "broken",
    "calibrated", "calibration", "chain", "checked", "cleaned", "closed",
    "closing", "complete", "completed", "condition", "cycles", "cycling",
    "damage", "damaged", "damper", "defective", "device", "door", "due",
    "electric", "existing", "failed", "failure", "fails", "faulty", "found",
    "functional", "gate", "gear", "high", "hydraulic", "inoperable",
    "inspected", "inspection", "installation", "installed", "intermittent",
    "is", "leak", "leaking", "linkage", "low", "lubricated", "maintenance",
    "maintained", "manual", "mechanism", "model", "motor", "needed",
    "needs", "new", "no", "noisy", "none", "normal", "not", "observed",
    "open", "opening", "operation", "operational", "operating", "original",
    "out", "overdue", "pending", "pneumatic", "relay", "remained",
    "remains", "removal", "removed", "repair", "repaired", "repairs",
    "replaced", "replacement", "required", "requires", "reset", "response",
    "responded", "responding", "running", "satisfactory", "scheduled",
    "seized", "serial", "service", "serviced", "slow", "solenoid", "starts",
    "starting", "status", "stopped", "stops", "stopping", "stuck", "switch",
    "tag", "test", "tested", "testing", "tripped", "type", "unit",
    "unresponsive", "unsatisfactory", "valve", "verified", "was", "were",
    "within", "working", "works", "worn",
    # Equipment nouns a finding can start with ("operator: stem packing ...").
    "arm", "bearing", "bracket", "cable", "cam", "coil", "conduit",
    "contactor", "coupling", "cover", "current", "doors", "entrance",
    "exit", "fuse", "gasket", "gearbox", "handle", "housing", "insulation",
    "lever", "limit", "mount", "packing", "position", "pulley",
    "resistance", "rod", "rotation", "seal", "sensor", "shaft", "speed",
    "spring", "sprocket", "stem", "stroke", "terminal", "torque", "travel",
    "valves", "voltage", "wheel", "wiring",
})
# A name followed by an action verb is a person even in lowercase
# ("valve operator: jane doe replaced it"); state words are not listed.
_OPERATOR_ACTION_VERBS = frozenset({
    "adjusted", "adjusts", "calibrated", "calibrates", "checked", "checks",
    "cleaned", "cleans", "completed", "completes", "found", "inspected",
    "inspects", "installed", "installs", "lubricated", "lubricates",
    "noted", "notes", "observed", "observes", "operated", "operates",
    "performed", "performs", "removed", "removes", "repaired", "repairs",
    "replaced", "replaces", "reported", "reports", "reset", "resets",
    "restarted", "restarts", "serviced", "services", "tested", "tests",
    "verified", "verifies",
})


def _equipment_qualified_operator(text: str, start: int) -> bool:
    before = text[:start].rstrip(" \t-")
    word = re.search(r"([A-Za-z]+)$", before)
    return bool(word and word[1].casefold() in _EQUIPMENT_OPERATOR_QUALIFIERS)


def _operator_field_is_private(text: str, match) -> bool:
    if match.group("name"):
        return True  # "operator name:" names a person whatever follows.
    head = re.split(r"[;\n]", text[match.end():], maxsplit=1)[0].strip()
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", head)
    if words and words[0].casefold() in _TECHNICAL_OPERATOR_VALUE:
        return False  # "operator: failed to respond" is a finding, not a name.
    if not _equipment_qualified_operator(text, match.start()):
        return True
    if re.match(r"[A-Za-z]*\d", head):
        return False  # Equipment tag/model value, e.g. "valve operator: X200".
    # Equipment label with a name-shaped value is still a person:
    # "valve operator: Jane Doe" / "valve operator: Jane Doe replaced it".
    if words and len(words) <= 3 and not (
            {w.casefold() for w in words} & _TECHNICAL_OPERATOR_VALUE) \
            and re.fullmatch(r"[A-Za-z][A-Za-z'’.-]*(?:[ ,]+[A-Za-z][A-Za-z'’.-]*){0,2}\.?", head):
        return True
    lowered = [w.casefold() for w in words]
    if (len(words) >= 2 and lowered[0] not in _TECHNICAL_OPERATOR_VALUE
            and (lowered[1] in _OPERATOR_ACTION_VERBS
                 or len(words) >= 3
                 and lowered[1] not in _TECHNICAL_OPERATOR_VALUE
                 and lowered[2] in _OPERATOR_ACTION_VERBS)):
        return True
    return bool(len(words) >= 2 and all(w[:1].isupper() for w in words[:2]))


def _private_detail_field(text: str) -> bool:
    if _PRIVATE_DETAIL.search(text):
        return True
    if any(_street_address_is_private(text, match)
           for match in _STREET_ADDRESS.finditer(text)):
        return True
    if any((match.group("qualifier") or "").casefold()
           not in _TECHNICAL_ADDRESS_QUALIFIERS
           for match in _ADDRESS_FIELD.finditer(text)):
        return True
    return any(_operator_field_is_private(text, match)
               for match in _OPERATOR_FIELD.finditer(text))


def contains_boilerplate(text: str) -> bool:
    """Legal/disclaimer boilerplate is never work evidence or report wording."""
    return bool(_BOILERPLATE.search(str(text)))


_NAMED_INDIVIDUAL = re.compile(
    r"\b(?:technician|engineer|operator|inspector|reported\s+by|performed\s+by)\s+"
    r"(?-i:[A-Z][a-z]+\s+[A-Z][a-z]+)\b", re.I)


def _named_individual(text: str) -> bool:
    for match in _NAMED_INDIVIDUAL.finditer(text):
        words = match.group().split()
        # A title-cased equipment heading ("Valve Operator Motor Failed")
        # is not a named person; a real name after an equipment label is.
        if (words[0].casefold() == "operator"
                and _equipment_qualified_operator(text, match.start())
                and {w.casefold() for w in words[1:]}
                & _TECHNICAL_OPERATOR_VALUE):
            continue
        return True
    return False


def contains_private_detail(text: str) -> bool:
    """A named technician/inspector or a street address, not contact fields."""
    value = str(text)
    return bool(_private_detail_field(value) or _named_individual(value))


def private_or_boilerplate(text: str) -> bool:
    """Technician names, street addresses and disclaimers stay out of write-ups.

    The original page is retained for review; only extracted facts, reader
    projections and drafted wording exclude these details (#1798).
    """
    value = str(text)
    return (contains_boilerplate(value) or _private_detail_field(value)
            or contains_private_contact(value))


def technical_source_text(text: str, *, allow_contact: bool = False) -> str:
    """Project only independently safe source spans, preserving their wording.

    A priced line/page is not an authorization to drop unrelated work.
    Source-authored semicolon/sentence boundaries and *positioned* table
    columns allow unpriced neighbors through. Mixed/unresolved fragments and
    unlabelled numeric-only cells are held for private source review rather
    than guessed into client Activity or an external model prompt. No image
    pixels are changed or approved by this text-only projection.

    ``allow_contact`` keeps phone and email text. Only the native report-row
    path sets it (contact details stay in the shared report); text sent to an
    external model never does.
    """
    if not isinstance(text, str):
        raise TypeError("Source text must be a string.")
    # A readable bank field is not necessarily a monetary amount. Remove its
    # entire source line (or contextual block) before preparing model input.
    text = _without_payment_instructions(text)
    safe = []
    table = None  # (physical width, excluded columns, original headings)
    financial_label = False

    for line in text.splitlines():
        if not line.strip():
            table = None
            financial_label = False
            continue
        cells = line.split("\t")
        if len(cells) > 1:
            # Headers identify *positions*, not values: a bare amount in the
            # Quote Amount column must never become an unlabelled safe number.
            headings = tuple(cell.strip() for cell in cells)
            excluded = set(table_price_columns(headings, ())) | set(
                ambiguous_price_columns(headings))
            if excluded:
                table = (len(cells), excluded, headings)
            elif table is not None and len(cells) != table[0]:
                table = None
            chosen = ((i, cell) for i, cell in enumerate(cells)
                      if table is None or i not in table[1])
            financial_label = False
        else:
            table = None
            label = line.strip().rstrip(" :")
            if _PRICE_LABEL.fullmatch(label) or (
                    _price_heading(label) and not re.search(r"\d", label)
                    and len(label) <= 60
                    and not re.search(r"\b(?:pending|requested|received|reviewed|approved|declined)\b", label, re.I)):
                financial_label = True
                continue
            if financial_label and _SOURCE_BARE_NUMBER.fullmatch(line):
                financial_label = False
                continue
            financial_label = False
            chosen = ((0, line),)
        for index, cell in chosen:
            # Only a known technical-column title can establish that a bare
            # number is a reading rather than a cost. Otherwise omit it.
            technical_number = bool(table and len(cells) == table[0]
                                    and index not in table[1]
                                    and re.search(
                                        r"\b(?:flow|pressure|temperature|rpm|cfm|gpm|"
                                        r"hours?|counts?|readings?|voltage|power|"
                                        r"kW|kWh|psi|amperage)\b", table[2][index], re.I))
            clauses = _SOURCE_CLAUSES.split(cell)
            permitted = []
            for clause in clauses:
                piece = clause.strip()
                if (not piece or contains_price(piece)
                        or _MONEY.search(piece)
                        or contains_boilerplate(piece)
                        or (not allow_contact and private_or_boilerplate(piece))
                        or _SOURCE_UNQUALIFIED_TOTAL.fullmatch(piece)
                        or (_SOURCE_BARE_NUMBER.fullmatch(piece) and not technical_number)):
                    continue
                permitted.append(piece)
            if permitted:
                # Retain authored punctuation when every clause is safe, and
                # keep dependent negative tails on the same activity line when
                # a preceding contact/price clause is removed.
                safe.append(cell.strip() if len(permitted) == len(clauses)
                            else "; ".join(permitted))
    return "\n".join(safe)


def _nonmonetary_detail(label, tail, *, heading=False):
    # Separators carry no semantic difference in imported table headings.
    detail = tail.lstrip(" \t,:/–—-([")
    if _NON_MONEY_LABEL_DETAIL.match(detail):
        return True
    # Units qualify quantities and estimates. They do not make Cost / kg,
    # Unit Price / kWh or Fee / hour nonfinancial: those are monetary rates.
    if (_QUANTITY_LABEL.fullmatch(label)
            and (_QUANTITY_LABEL_DETAIL.match(detail) or _TECHNICAL_HEADING_DETAIL.match(detail))):
        return True
    # Quote dates/statuses are metadata; Amount Received remains financial.
    # In narrative, "Quote received from Acme: 500" assigns an actual amount.
    return bool(heading and _REFERENCE_LABEL.fullmatch(label)
                and _REFERENCE_METADATA.match(detail))


def _reference_metadata_prefix(label, prefix):
    # Imported schemas may put Date/Reference/Count before the quote label.
    # Quote Amount and financial labels still describe monetary values.
    return bool(_REFERENCE_LABEL.fullmatch(label) and _LEADING_REFERENCE_METADATA.search(prefix))


def contains_price(text):
    if _MONEY.search(text):
        return True
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for n, line in enumerate(lines):
        for match in _PRICE_LABEL.finditer(line):
            tail = line[match.end():]
            if (_nonmonetary_detail(match.group(), tail)
                    or _reference_metadata_prefix(match.group(), line[:match.start()])):
                continue
            # Bind the value to a monetary label, rather than to any digit in
            # the sentence. Dates, equipment identifiers and measurements in
            # maintenance discussions are not prices.
            # "Budget for 2026" names a period. Continue checking any actual
            # amount after that period; plain "Budget: 2026" remains monetary.
            value_tail = _PRICE_PERIOD_PREFIX.sub("", tail, count=1)
            for amount_pattern in (_AMOUNT_AFTER_LABEL, _AMOUNT_AFTER_PROSE):
                amount = amount_pattern.match(value_tail)
                if amount and not _TECHNICAL_VALUE_SUFFIX.match(value_tail[amount.end():]):
                    return True
            if not tail.strip(" .:;") and re.search(
                    r"(?<![\w/.-])" + _AMOUNT_VALUE + r"\s*[:–-]?\s*$", line[:match.start()], re.I):
                return True
            # PDF text often puts a monetary table heading and its bare amount
            # on separate lines. Only a heading may claim the next line's value.
            if (not tail.strip(" .:;") and n + 1 < len(lines)
                    and re.fullmatch(r"\s*" + _AMOUNT_VALUE + r"\s*", lines[n+1], re.I)):
                return True
    return False


def contains_plain_amount(text):
    """A number written like money, without a currency or a price label.

    1,250 / 1250.00, or a longer whole number right after total, paid and the
    like. Too broad for ordinary text: readings and versions look the same. Use
    it only where the text already names something that has an amount.
    """
    return any(not _TECHNICAL_VALUE_SUFFIX.match(text[match.end():])
               for match in _PLAIN_AMOUNT.finditer(text))


def _price_heading(title):
    # This complete, unit-qualified engineering heading is not a quotation.
    # Word can wrap or join its words. Extra financial/mixed labels must still
    # reach the ordinary gate; a unit anywhere in a heading is not a waiver.
    if _ENGINEERING_LOAD_ESTIMATE.fullmatch(" ".join(title.split())):
        return False
    return (any(not _nonmonetary_detail(match.group(), title[match.end():], heading=True)
                and not _reference_metadata_prefix(match.group(), title[:match.start()])
                for match in _PRICE_LABEL.finditer(title))
            or bool(re.search(r"\b(?:tax|total charge)\b", title, re.I))
            or title.strip().casefold() == "rate")


def _mixed_price_heading(title):
    """A flattened Word heading can name several different columns at once.

    Removing that physical column would discard technical content rather than
    reliably remove prices. Preserve it until its headings have been reviewed.
    """
    return _price_heading(title) and bool(re.search(
        r"\b(?:description|recommendation|deficienc(?:y|ies)|scope|condition|useful\s+life|replacement\s+timing)\b",
        title, re.I,
    ))


def price_column(title, kind=""):
    # Even a supplied currency type is not enough to discard a mixed heading.
    return not _mixed_price_heading(title) and (kind == "currency" or _price_heading(title))


def logical_table_columns(columns):
    """Recover the explicit four- and five-column ENFRA capital header variants.

    Other mixed headers stay ambiguous. This recognizes the complete ordered
    canonical label sequences and their exact grid widths, never data values.
    """
    values = tuple(columns)
    if (len(values) == 4
            and re.sub(r"[^a-z]", "", values[0].casefold()) ==
            "equipmentdescriptionendofusefullifecostsummaryofdeficiency"
            and all(not title.strip() or re.fullmatch(r"(?:Column|Detail)\s+[234]", title.strip(), re.I)
                    for title in values[1:])):
        return ("Equipment Description", "End of Useful Life", "Cost", "Summary of deficiency")
    # This five-column Word header has two visual lines. The second line
    # contains “Life” (column 2) and “Sub.” (column 5), but OOXML flattens
    # both after the first line. Recover only this complete known sequence.
    if (len(values) == 5
            and re.sub(r"[^a-z]", "", values[0].casefold()) ==
            "equipmentdescriptionendofusefulcostsummaryofdeficiencydatelifesub"
            and all(not title.strip() or re.fullmatch(r"(?:Column|Detail)\s+[2345]", title.strip(), re.I)
                    for title in values[1:])):
        return ("Equipment Description", "End of Useful Life", "Cost", "Summary of deficiency", "Date Sub.")
    return values


def _table_headings(columns, rows):
    """Inspect adjacent header lines before the first numeric data row."""
    columns = logical_table_columns(columns)
    header_rows = [columns]
    for row in rows[:3]:
        if any(re.search(r"\d", str(cell)) for cell in row):
            break
        # A standalone total label marks a data row, not a heading
        # continuation. An exact-cell correction can leave a totals row
        # digit-free ("Grand total" / "Amount omitted"); folding it into the
        # headings would invent an ambiguous/price heading from report data
        # and keep flagging the corrected table as pricing. Use the same
        # total-cell pattern as the total-row gate in table_has_pricing.
        if any(re.fullmatch(r"(?:grand\s+)?total\s*:?[ ]*", str(cell).strip(), re.I)
               for cell in row):
            break
        # A sentence is a data cell, not a wrapped heading label. Folding a
        # digit-free data row ("Quote in preparation" under Status, beside a
        # sentence of notes) would turn an ordinary Status column into a
        # pricing heading and silently drop it from the report.
        if any(len(str(cell).split()) >= 5 for cell in row):
            break
        header_rows.append(row)
    # A standalone missing-reading dash is data, not a heading continuation.
    # Ignore it only in this inferred view; never rewrite the supplied cells
    # or weaken explicit price headings, currency types or monetary values.
    return tuple(" ".join(row[i] for n, row in enumerate(header_rows)
                          if i < len(row) and (n == 0 or row[i].strip() not in {"-", "–", "—"}))
                 for i in range(len(columns)))


def ambiguous_price_columns(columns, rows=()):
    """Columns needing header correction before any price filtering is safe."""
    return tuple(i for i, title in enumerate(_table_headings(columns, rows)) if _mixed_price_heading(title))


def receivable_amount_columns(columns):
    """Aged receivable buckets are monetary only in an explicit invoice context."""
    headings = tuple(" ".join(str(c).casefold().split()) for c in logical_table_columns(columns))
    invoice = any(re.search(r"\binvoice\b|accounts? receivable", c) for c in headings)
    money = any(re.search(r"\bamount(?: due)?\b|\bbalance\b", c) for c in headings)
    if not (invoice and money):
        return ()
    return tuple(i for i, title in enumerate(headings)
                 if title in {"current", "total", "grand total", "balance", "balance due", "amount due", "invoice amount"}
                 or re.fullmatch(r"[\dG]+\s*[-–]\s*(?:[\dG]+|over)(?:\s*days?)?", title, re.I))


def table_price_columns(columns, rows):
    excluded = {i for i, title in enumerate(_table_headings(columns, rows)) if price_column(title)}
    excluded.update(receivable_amount_columns(columns))
    return tuple(sorted(excluded))


def proposal_price_columns(columns, rows=()):
    """Money-only headings in proposal schedules, not engineering tables.

    Bare Total and Unit Rate are common commercial headings whose numeric
    cells lack a currency marker. Their source columns remain immutable; only
    the report-facing projection excludes them.
    """
    excluded = set(table_price_columns(columns, rows))
    excluded.update(i for i, title in enumerate(logical_table_columns(columns))
                    if " ".join(str(title).casefold().split()) in {
                        "unit rate", "unit rates", "total", "totals", "grand total",
                    })
    return tuple(sorted(excluded))


def schema_price_columns(columns, rows, *, kinds=()):
    """Keep raw-title/type guards, with the same complete load-heading proof."""
    headings = _table_headings(columns, rows)
    excluded = []
    for i, title in enumerate(columns):
        kind = kinds[i] if i < len(kinds) else ""
        engineering = _ENGINEERING_LOAD_ESTIMATE.fullmatch(" ".join(headings[i].split()))
        if price_column(title, kind) and (kind == "currency" or not engineering):
            excluded.append(i)
    return tuple(excluded)


def table_has_pricing(columns, rows, *, work_orders=False, destination=None):
    """Check client tables; an explicit AR destination identifies bare financial headings.

    The destination must be the current output block, not the source label.
    Default behavior remains unchanged for existing non-AR callers.
    """
    if destination:
        from app.monthly_report_financial_policy import may_show_billed_amounts
        if may_show_billed_amounts(destination):
            headings = tuple(" ".join(str(c).casefold().split())
                             for c in logical_table_columns(columns))
            # These exact headers describe money in Accounts Receivable even
            # without an invoice or currency heading. Do not reinterpret
            # explicitly technical headings or status counts.
            monetary = {
                "balance", "balance due", "outstanding balance", "open balance",
                "unpaid balance", "remaining balance", "aged balance",
                "current balance", "current", "total", "grand total",
                "payment", "payments", "payment amount", "amount paid",
                "credit", "credits", "credit amount", "aged total", "aging total",
            }
            indexes = (i for i, title in enumerate(headings)
                       if title in monetary or re.fullmatch(
                           r"\d+\s*[-–]\s*\d+(?:\s*days?)?|\d+\s*\+(?:\s*days?)?",
                           title))
            if any(i < len(row) and re.search(r"\d", row[i])
                   for i in indexes for row in rows):
                return True
    if ambiguous_price_columns(columns, rows) and any(any(str(cell).strip() for cell in row) for row in rows):
        return True
    if any(contains_price("\t".join(row)) for row in rows):
        return True
    if any(any(i < len(row) and re.search(r"\d", row[i]) for row in rows) for i in table_price_columns(columns, rows)):
        return True
    # An unlabeled Total/500 row is ambiguous and must be clarified before export.
    # Explicit engineering/count headers distinguish legitimate technical totals.
    technical = work_orders or bool(re.search(r"\b(?:counts?|hours?|temperature|pressure|flow|gpm|readings?|work.orders?|PM|CM)\b", " ".join(columns), re.I))
    return not technical and any(any(re.fullmatch(r"(?:grand\s+)?total\s*:?[ ]*", cell.strip(), re.I) for cell in row)
                                 and any(re.fullmatch(r"[\d,.()\s+-]+", cell.strip()) and re.search(r"\d", cell) for cell in row) for row in rows)


def price_free_table(spec: "BlockSpec", block: "ResolvedBlock") -> tuple["BlockSpec", "ResolvedBlock", tuple[str, ...]]:
    """Return an editable client copy and the removed pricing-column labels.

    Saved snapshots and originals are immutable inputs. Only identified pricing
    columns are removed; money inside narrative/detail cells remains visible
    for correction and is still rejected by the normal preflight gate. Extra
    cells with no supplied header get neutral headers instead of being lost.
    Callers must explain the removed columns before saving this revised draft.
    Accounts Receivable keeps its columns: it may show what ENFRA bills (#458).
    """
    from app.monthly_report_financial_policy import may_show_billed_amounts
    from app.monthly_report_model import ColumnSpec, folded_continuation_indices

    if may_show_billed_amounts(spec.key):
        return spec, block, ()
    removed = []

    def filter_rows(columns, rows, currency=()):
        width = max((len(row) for row in rows), default=len(columns))
        headings = tuple(columns) + tuple(
            f"Detail {n + 1}" for n in range(len(columns), width)
        )
        headings = logical_table_columns(headings)
        excluded = (set(proposal_price_columns(headings, rows)
                        if spec.key == "proposals" else table_price_columns(headings, rows))
                    | set(currency)) - set(ambiguous_price_columns(headings, rows))
        removed.extend(headings[n] for n in sorted(excluded))
        indexes = tuple(n for n in range(len(headings)) if n not in excluded)
        filtered = tuple(tuple(row[n] if n < len(row) else "" for n in indexes) for row in rows)
        return headings, indexes, filtered if indexes else ()

    updated_spec = spec
    updated_rows = block.rows
    if spec.type in ("table", "work_order_grid"):
        headings, indexes, updated_rows = filter_rows(
            tuple(c.title for c in spec.columns), block.rows,
            schema_price_columns(tuple(c.title for c in spec.columns), block.rows,
                                 kinds=tuple(c.type for c in spec.columns)),
        )
        keys = {c.key for c in spec.columns}
        columns = [replace(column, title=headings[n]) for n, column in enumerate(spec.columns)]
        for n in range(len(columns), len(headings)):
            key = f"unmapped_detail_{n + 1}"
            while key in keys:
                key += "_extra"
            keys.add(key)
            columns.append(ColumnSpec(key, headings[n]))
        updated_spec = replace(spec, columns=tuple(columns[n] for n in indexes))
    tables = []
    consumed = folded_continuation_indices(block.extra_tables)
    header_width = 0
    header_excluded = ()
    for position, table in enumerate(block.extra_tables):
        if position in consumed:
            # A folded fragment renders under its header table's schema, so
            # removing that table's pricing columns must clear the matching
            # fragment cells too; otherwise the price survives under a
            # neutral heading. The fragment stays headerless and keeps
            # folding into the filtered header table.
            if header_excluded is None:
                continue  # Its header table was removed whole; so is it.
            indexes = tuple(n for n in range(header_width) if n not in header_excluded)
            rows = tuple(tuple(row[n] if n < len(row) else "" for n in indexes)
                         for row in table.rows)
            tables.append(replace(table, rows=rows))
            continue
        headings, indexes, rows = filter_rows(table.columns, table.rows)
        header_width = len(headings)
        # None marks a header table removed whole (every column priced);
        # its fragments have no surviving schema to fold into.
        header_excluded = (None if headings and not indexes else
                           tuple(n for n in range(len(headings)) if n not in indexes))
        if indexes:
            tables.append(replace(table, columns=tuple(headings[n] for n in indexes), rows=rows))
        elif not headings:
            tables.append(table)
    updated_block = replace(block, rows=updated_rows, extra_tables=tuple(tables))
    if updated_spec != spec or updated_block != block:
        from app.monthly_report_asset_review import preserve_asset_reviews
        updated_block = replace(updated_block, reviewed_fingerprint="", client_reviewed_fingerprint="")
        updated_block = preserve_asset_reviews(block, updated_block)
    return updated_spec, updated_block, tuple(dict.fromkeys(removed))


def numeric_only_page(text):
    """Numbers without meaningful extracted labels need original-page review.

    A recognized page-number footer is not evidence of a numeric table. Remaining
    numbers may be a chart, technical readings, or unlabeled financial data;
    native text alone cannot decide which.
    """
    without_footer = re.sub(r"\b(?:page|pg)\s*\d+(?:\s*(?:of|/)\s*\d+)?\b",
                            " ", text, flags=re.I)
    return bool(re.search(r"\d", without_footer)) and all(
        word.casefold() in {"fi", "fl", "ff", "ffi", "ffl", "st"}
        for word in re.findall(r"[A-Za-z]+", without_footer))


# Readable banking fields on a source page are never a client attachment.
# Ordinary job, PO, utility-account and equipment identifiers are not proof.
# Horizontal whitespace plus, at most, the immediately following line. Do
# not erase page/layout boundaries or sweep an unrelated identifier into a block.
# One character for one character, so positions still match the source text.
_PAYMENT_FOLD = str.maketrans(dict.fromkeys("\u00a0\u2007\u2008\u2009\u200a\u202f", " ")
                              | dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-") | {"\uff1a": ":"})
_OTHER_LINE_BREAK = re.compile("\r(?!\n)|[\v\f\x1c-\x1e\x85\u2028\u2029]")
_PAYMENT_HINT = re.compile(r"account|acct|a/c|routing|\bABA|RTN|IBAN|SWIFT|BIC|card|visa|amex|american", re.I)
_PAYMENT_LABEL_GAP = r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
# A label can be followed by punctuation or dotted leaders before its value.
_PAYMENT_LEADER = r"[ \t]{0,200}(?:[#:=|._\-…][ \t]{0,20}){0,80}(?:\r?\n[ \t]{0,200})?"
_PAYMENT_NUMBER_LABEL = r"(?:" + _PAYMENT_LABEL_GAP + r"(?:number|no\.?))?"
_PAYMENT_VALUE = _PAYMENT_LEADER + r"\d(?:[ -]?\d){5,}\b"
_BANK_ACCOUNT_LABEL = (
    r"\b(?:(?:bank|checking|savings|deposit|beneficiary|payee|remittance|ACH|EFT|wire)"
    + _PAYMENT_LABEL_GAP + r"(?:account|acct\.?)|(?:beneficiary|payee)" + _PAYMENT_LABEL_GAP + r"a/c)")
_PAYMENT_ID = re.compile(
    r"(?:" + _BANK_ACCOUNT_LABEL + r"|\b(?:(?:ABA|ACH|wire|bank)"
    + _PAYMENT_LABEL_GAP + r"(?:routing|RTN)|ABA" + _PAYMENT_LABEL_GAP
    + r"(?:number|no\.?|#))|(?:^|[|;•*·])[ \t]*routing" + _PAYMENT_LABEL_GAP
    + r"(?:number|no\.?|#))" + _PAYMENT_NUMBER_LABEL
    + _PAYMENT_VALUE, re.I | re.M)
# A US routing number is always nine digits. Requiring exactly nine lets the
# short labels vendors print ("ABA:", "ABA/Routing", "RTN") stand on their own.
# A bare "routing" must open its field: pipe, cable and duct routing is
# ordinary technical wording.
_ROUTING_VALUE = r"(?:\d{9}|\d{4}[ -]\d{4}[ -]\d|\d{3}[ -]\d{3}[ -]\d{3})(?!\d)"
_ROUTING_WORD = r"(?:ABA|RTN|routing|transit|number|no\.?|code|#)"
# Spaces belong to one side of the optional punctuation only: two adjacent
# space runs would let a heading without a value be retried in countless ways.
_ROUTING_TAIL = r"(?:[ \t]{0,8}(?:[(/&,-][ \t]{0,8})?" + _ROUTING_WORD + r"\)?){"
_ROUTING_ID = re.compile(
    r"(?:\b(?:ABA|RTN)\b" + _ROUTING_TAIL + r"0,6}|\brouting\b" + _ROUTING_TAIL + r"1,6}"
    + r"|(?:^[ \t]*|[|;:,•*·\t][ \t]{0,20})routing\b)" + _PAYMENT_LEADER + _ROUTING_VALUE, re.I | re.M)
_CARD_LABEL = (r"\b(?:(?:credit|debit|payment)[ \t]+card|visa(?:[ \t]+card)?|master[ \t]?card|amex"
               r"|american[ \t]+express)(?:[ \t]+(?:number|no\.?))?")
_CARD_ID = re.compile(r"(?:" + _CARD_LABEL + r"|\bcard[ \t]+(?:number|no\.?|#))"
                      + _PAYMENT_LEADER + r"\d(?:[ -]?\d){12,18}\b", re.I)
# Pipe, cable or duct routing can have a nine-digit number of its own.
_TECHNICAL_WORD = (
    r"\b(?:conduits?|cabl(?:es?|ing)|pip(?:es?|ing)|duct(?:s|work)?|wiring|tubing|hoses?|refrigerant|drain(?:s|age)?"
    r"|condensate|vents?|risers?|raceways?|trays?|fib(?:er|re)|valves?|pumps?|feeders?|hangers?|panels?|sensors?"
    r"|signal|controls?|network|data|power|electrical|mechanical|plumbing|hydronic|water|steam|gas|air|exhaust|sewer)\b")
_TECHNICAL_WORDING = re.compile(_TECHNICAL_WORD, re.I)
_TECHNICAL_ROUTE = re.compile(_TECHNICAL_WORD + r"[ \t:;,|-]{1,8}$", re.I)
_BANKING_WORD = re.compile(  # "Wire" alone is as likely to be electrical.
    r"\b(?:ABA|ACH|EFT|bank(?:ing)?|pay(?:ments?|ee|able)?|remit(?:tance)?|deposits?|beneficiary|accounts?|acct"
    r"|funds|transfers?|checking|savings|credit[ \t]+union)\b", re.I)
# A door, badge or device card is not a payment card, whatever its length.
_DEVICE_CARD = re.compile(
    r"\b(?:access|badge|key|prox(?:imity)?|RFID|HID|ID|identification|credential|smart|swipe|entry|gate|door|parking"
    r"|security|employee|staff|contractor|worker|visitor|member(?:ship)?|elevator|SIM|SD|modem|cellular|wireless|LTE"
    r"|phone|calling|control|controller|circuit|network|interface|memory|flash|storage|module|processor|PLC|video"
    r"|graphics|sound|expansion|input|output|analog|digital|relay|I/O|time|punch|index|job|work|inventory|warranty"
    r"|insurance|health|medical|library|registration|certification|license|EPA|OSHA)[ \t-]{1,8}$", re.I)
_MASKED_PAYMENT_ID = re.compile(
    r"(?:" + _BANK_ACCOUNT_LABEL + _PAYMENT_NUMBER_LABEL + r"|" + _CARD_LABEL + r")"
    r"(?:" + _PAYMENT_LEADER + r"[X*•](?:[ -]?[X*•]){1,23}[ -]?\d{2,6}\b"
    r"|[ \t]{0,20}[:(]?[ \t]{0,20}end(?:ing|s)[ \t]{1,20}(?:in|with)[ \t]{0,20}[:#]?[ \t]{0,20}\d{4}\b)", re.I)
_PAYMENT_SENTENCE_ID = re.compile(
    r"\b(?:remit|send|make|submit|wire|transfer|deposit)[ \t]+(?:all[ \t]+|your[ \t]+|the[ \t]+)?"
    r"(?:payments?|funds)\b[^\n]{0,80}?\b(?:account|acct\.?)" + _PAYMENT_NUMBER_LABEL + _PAYMENT_VALUE, re.I)
# Explicit international bank fields can contain letters as well as digits.
# Match a labeled, bounded identifier; do not treat an arbitrary account or
# equipment code as banking information. This is a content hold, not a claim
# that a recognized identifier is valid or complete.
_IBAN_BODY = r"[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}"
_BIC_BODY = r"[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?"
_BIC_CAPITALS = r"(?-i:" + _BIC_BODY + r")"
# Common words with a bank code's eight or eleven letters: "SWIFT RESPONSE".
_NOT_A_BIC = (
    r"(?!(?:response|reaction|delivery|recovery|dispatch|progress|decision|solution|services|controls|electric"
    r"|plumbing|cleaning|engineer|director|operator|mechanic|lighters|replacement|restoration|cooperation"
    r"|engineering|contractors|electrician|coordinator)\b)")
_BIC_PAIR = r"(?:SWIFT[ \t]*/[ \t]*BIC|BIC[ \t]*/[ \t]*SWIFT)"
_BIC_LABEL = r"(?:" + _BIC_PAIR + r"|SWIFT|BIC)"
_BANK_FIELD_GAP = (r"(?:[ \t]*[:=#][ \t]*(?:\r?\n[ \t]*)?|[ \t]+(?:(?:[.…_-][ \t]{0,20}){1,80}+(?:\r?\n[ \t]*)?)?"
                   r"|[ \t]*\r?\n[ \t]*)")
_IBAN_LABEL = re.compile(r"\bIBAN\b", re.I)
_IBAN_ID = re.compile(
    r"\bIBAN\)?(?:[ \t]+(?:number|no\.?))?" + _BANK_FIELD_GAP + r"(?P<value>" + _IBAN_BODY + r")(?![A-Z0-9])",
    re.I | re.M)
# A clearly labeled code counts in any case, and so does one with a digit.
# "Swift response" and "Swift Electric" are ordinary wording: after the bare
# word "swift", it or a code of letters only must be printed in capitals.
_BIC_ID = re.compile(
    r"\b(?:" + _BIC_LABEL + r"(?:[ \t]+(?:code|identifier|number|no\.?)" + _BANK_FIELD_GAP
    + r"|[ \t]*[:=#][ \t]*(?:\r?\n[ \t]*)?|" + _BANK_FIELD_GAP + r"(?=[A-Z]{6,10}\d))" + _BIC_BODY
    + r"|" + _BIC_PAIR + _BANK_FIELD_GAP + _BIC_BODY
    + r"|(?:BIC|(?-i:SWIFT))" + _BANK_FIELD_GAP + _NOT_A_BIC + _BIC_BODY
    + r"|SWIFT" + _BANK_FIELD_GAP + _NOT_A_BIC + _BIC_CAPITALS + r")(?![A-Z0-9])", re.I | re.M)
# PDF text extraction may wrap the identifier itself, not just its heading.
# Keep this to one adjacent line break and a labeled IBAN-shaped prefix; the
# projection removes every line touched by the match. This is a privacy hold,
# not an attempt to validate the account number.
_WRAPPED_IBAN_ID = re.compile(
    r"\bIBAN\)?(?:[ \t]+(?:number|no\.?))?" + _BANK_FIELD_GAP
    + r"(?P<value>[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){0,29}[ \t]*\r?\n[ \t]*"
    # Typical grouped continuations have up to four characters per group;
    # a longer unbroken continuation must contain a digit. This keeps a
    # following ordinary sentence from being consumed as banking data.
    + r"(?:[A-Z0-9]{1,4}(?:[ -][A-Z0-9]{1,4}){0,9}"
    + r"|(?=[A-Z0-9]{5,30}(?![A-Z0-9]))(?=[A-Z0-9]*\d)[A-Z0-9]{5,30}))"
    + r"(?![A-Z0-9])", re.I | re.M)
# Even an incomplete labeled identifier is payment data. If its continuation
# cannot be safely located, the reader projection keeps the whole page local.
_PARTIAL_IBAN_ID = re.compile(
    r"\bIBAN\)?(?:[ \t]+(?:number|no\.?))?" + _BANK_FIELD_GAP
    + r"[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){0,10}", re.I | re.M)
# A longer word inside the value is the next field, not one of its groups.
_WORD_AFTER_IBAN = re.compile(r"[ -][A-Z]{5,}(?![A-Z0-9])", re.I)
# Require a heading or labeled field. A sentence mentioning (or negating)
# instructions is not a payment block, especially near a utility account.
_PAYMENT_CONTEXT = re.compile(
    r"(?:^|[|•*·])[ \t]*(?:remit(?:tance)?[ \t]+(?:info(?:rmation)?|instructions|details)|"
    # An account below a mailing block can be the customer's own number.
    r"(?P<mailing>remit[ \t]+to(?:[ \t]+[A-Za-z][A-Za-z0-9 .,&()/-]{0,75})?|"
    r"(?:please[ \t]+)?(?:remit|send|make|submit)[ \t]+(?:all[ \t]+|your[ \t]+)?"
    r"payments?(?:[ \t]+(?:to|by|via)(?:[ \t]+[A-Za-z][A-Za-z0-9 .,&()/-]{0,75})?)?)|"
    r"pay(?:ments?)?[ \t]+(?:by|via)[ \t]+(?:wire|ACH|EFT|electronic|direct)(?:[ \t]*[/&][ \t]*(?:wire|ACH|EFT))?|"
    r"electronic[ \t]+(?:funds[ \t]+)?(?:payments?|transfers?)|"
    r"(?:bank[ \t]+name|bank|beneficiary(?:[ \t]+(?:name|bank))?)(?=[ \t]*:)|"
    r"(?:bank|banking)[ \t]+(?:instructions|details|info(?:rmation)?)|"
    r"direct[ \t]+deposit|payment[ \t]+(?:instructions|details|info(?:rmation)?)|"
    r"(?:EFT|ACH|wire(?:[ \t]*[/&][ \t]*ACH)?)[ \t]+(?:payments?|transfer|details|instructions)|"
    r"EFT[ \t]*\([ \t]*wire[ \t]*/[ \t]*ACH[ \t]*\)[ \t]+payments?)"
    r"(?:[ \t]+(?:details|info(?:rmation)?|instructions|payments?|transfers?|deposits?))*"
    r"(?:[ \t]*[-–—][ \t]*|[ \t]*:|[ \t]*(?=\r?$))", re.I | re.M)
_NEGATED_PAYMENT_CONTEXT = re.compile(
    r"^[ \t]*(?:none\b|n[ \t]*/[ \t]*a\b|not\b|no[ \t]+(?:bank|payment|remittance)\b)", re.I)
_CONTEXTUAL_FIELD = (
    r"(?:(?:account|acct\.?)[ \t]{0,200}+(?:\r?\n[ \t]{0,200}+)?(?:#|no\.?|number)?"
    r"|a/c[ \t]*(?:#|no\.?|number)"
    r"|routing(?:(?:" + _PAYMENT_LABEL_GAP + r"(?:number|no\.?|#)))?"
    r"|(?:ABA|RTN)(?:" + _PAYMENT_LABEL_GAP + r"Routing)?)" + _PAYMENT_VALUE)
_CONTEXTUAL_PAYMENT_ID = re.compile(
    r"(?:^[ \t]*|[|;•*·\t][ \t]{0,20})" + _CONTEXTUAL_FIELD, re.I | re.M)
# On the same line, behind an explicit bank field, the label needs no opening.
_TRAILING_PAYMENT_ID = re.compile(r"(?<![A-Za-z0-9])" + _CONTEXTUAL_FIELD, re.I)
_SPLIT_PAYMENT_LABEL = re.compile(
    r"\b(remit(?:tance)?|banking|payment|eft|ach|wire|aba|bank|direct)[ \t]*\r?\n[ \t]*"
    r"(?=(?:account|acct|routing|rtn|instructions|details|information|payments?|transfer|deposit)\b)",
    re.I,
)
_PAYMENT_TABLE_HEADING = re.compile(
    r"^(?:(?:" + _BANK_ACCOUNT_LABEL + r"|(?:ABA|ACH|wire|bank)\s+(?:routing|RTN)|"
    r"routing\s+(?:number|no\.?|#)|ABA\s+(?:number|no\.?|#))"
    r"(?:\s+(?:number|no\.?))?)\s*(?:[:#]\s*)?$", re.I)
_PAYMENT_TABLE_VALUE = re.compile(r"^[ \t]*\d(?:[ -]?\d){5,}[ \t]*$")
_ROUTING_TABLE_HEADING = re.compile(
    r"^(?:(?:bank|wire|ACH)[ \t]+)?(?:ABA|RTN|routing)" + _ROUTING_TAIL + r"0,6}[ \t]*[:#]?$", re.I)
_ROUTING_TABLE_VALUE = re.compile(_ROUTING_VALUE)
# On its own line this is also a pipe, cable or return-air heading.
_BARE_ROUTING_HEADING = re.compile(r"(?:RTN|routing)[ \t]*[:#]?", re.I)
_BANK_NAME_HEADING = re.compile(
    r"(?:bank(?:[ \t]+name)?|account[ \t]+name|beneficiary(?:[ \t]+(?:name|bank))?|payee)[ \t]*:?", re.I)
_NUMBER_LINE = re.compile(r"(?:number|no\.?|#)[ \t]*[:#]?", re.I)
# Any other label line, with a colon or as a usual heading on a service form.
_OTHER_LABEL = re.compile(
    r"[^:]{1,60}:|[A-Za-z ]{1,40}[ \t]routing"
    r"|(?:work[ \t]+order|purchase[ \t]+order|WO|PO|invoice|order|job|ticket|project|contract|customer|serial|model"
    r"|asset|equipment|tag|meter|phone|telephone|tel\.?|fax|cell|mobile|date|site|technician)"
    r"(?:[ \t]+(?:number|no\.?|ID|name))?[ \t]*#?", re.I)
_UNAVAILABLE_VALUE = re.compile(
    r"(?:none|nil|n[ \t]*/?[ \t]*a|not|no[ \t]+(?:bank|payment|remittance|account)|tbd|to[ \t]+be|unavailable|unknown"
    r"|pending|blank|withheld|omitted|on[ \t]+file|see)\b|[-_.]+$", re.I)
_DATE_OR_PHONE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{4}|\d{3}-\d{3}-\d{4}")
_ACCOUNT_TABLE_HEADING = re.compile(r"^(?:account|acct\.?)(?:[ \t]+(?:number|no\.?))?[ \t]*[:#]?$", re.I)
_IBAN_TABLE_HEADING = re.compile(
    r"^(?:IBAN(?:[ \t]+(?:number|no\.?))?|international[ \t]+bank[ \t]+account[ \t]+number[ \t]*\([ \t]*IBAN[ \t]*\))[ \t]*[:#]?$", re.I)
_BIC_TABLE_HEADING = re.compile(
    r"^" + _BIC_LABEL + r"(?:[ \t]+(?:code|identifier|number|no\.?))?[ \t]*[:#]?$", re.I)
_IBAN_TABLE_VALUE = re.compile(_IBAN_BODY, re.I)
_BIC_TABLE_VALUE = re.compile(_BIC_BODY, re.I)
_IBAN_TABLE_PREFIX = re.compile(r"[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){0,29}", re.I)


def _payment_table_has_value(text):
    """Bind an explicit bank column to its own cells, not unrelated rows."""
    if "\t" not in text:
        return False
    columns = ()
    width = 0
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) < 2:
            columns, width = (), 0
            continue
        headings = tuple((index, pattern) for index, cell in enumerate(cells)
                         for heading, pattern in ((_PAYMENT_TABLE_HEADING, _PAYMENT_TABLE_VALUE),
                                                  (_ROUTING_TABLE_HEADING, _ROUTING_TABLE_VALUE),
                                                  (_IBAN_TABLE_HEADING, _IBAN_TABLE_VALUE),
                                                  (_BIC_TABLE_HEADING, _BIC_TABLE_VALUE))
                         if heading.fullmatch(cell.strip()))
        if headings:
            columns, width = headings, len(cells)
            continue
        if columns and len(cells) == width:
            if any(pattern.fullmatch(cells[index].strip()) or
                   (pattern is _IBAN_TABLE_VALUE and _IBAN_TABLE_PREFIX.fullmatch(cells[index].strip()))
                   for index, pattern in columns):
                return True
        elif columns:
            columns, width = (), 0
    return False


def _international_payment_matches(text):
    """Don't bind a table heading to the first cell of the following row."""
    # Read every IBAN label on its own. A group such as "BANK" may belong to
    # the identifier or start the next field, so one match must not hide another.
    labels = [label.start() for label in _IBAN_LABEL.finditer(text)]
    for pattern in (_IBAN_ID, _BIC_ID, _WRAPPED_IBAN_ID, _PARTIAL_IBAN_ID):
        for match in (pattern.finditer(text) if pattern is _BIC_ID
                      else filter(None, (pattern.match(text, start) for start in labels))):
            if pattern is _WRAPPED_IBAN_ID:
                compact = re.sub(r"[ \t\r\n-]", "", match.group("value"))
                if len(compact) < 15:
                    continue
            if "\n" in match.group():
                start = text.rfind("\n", 0, match.start()) + 1
                end = text.find("\n", match.start())
                cells = text[start:end].split("\t") if end >= 0 else ()
                if sum(bool(cell.strip()) for cell in cells) > 1:
                    # A label-only table heading does not own the next row's
                    # first cell. A wrapped value that already starts beside
                    # the label in this very cell has explicit ownership.
                    first_cell = text[match.start():end].split("\t", 1)[0]
                    inline_value = (pattern in (_WRAPPED_IBAN_ID, _PARTIAL_IBAN_ID) and
                                    re.search(r"\b[A-Z]{2}\d{2}", first_cell, re.I))
                    if not inline_value:
                        continue
            yield match


def _whole_iban(match):
    """Whether this field shows its entire IBAN, not a start and other words."""
    if match.re not in (_IBAN_ID, _WRAPPED_IBAN_ID):
        return False
    value = match.group("value")
    word = _WORD_AFTER_IBAN.search(value)
    return word is None or len(re.sub(r"[^A-Z0-9]", "", value[:word.start()], flags=re.I)) >= 15


def _technical_routing(text, match):
    """A pipe, cable or duct route, not a bank's routing number."""
    label = re.search(r"routing", match.group(), re.I)
    if label is None or re.match(r"ABA|RTN", match.group(), re.I):
        return False
    start = match.start() + label.start()
    line = max(start - 200, text.rfind("\n", 0, start) + 1)
    end = text.find("\n", match.end(), match.end() + 200)
    before, after = text[line:start], text[match.end():end if end >= 0 else match.end() + 200]
    if _TECHNICAL_ROUTE.search(before):
        return True
    if not before.strip() or before.rstrip(" ")[-1:] in ("|", "•", "*", "·", "\t"):
        return False  # It opens its own line or cell.
    if _BANKING_WORD.search(before) or _BANKING_WORD.search(after):
        return False
    named = re.match(r"routing[ \t]{0,8}[(/&,-]?[ \t]{0,8}" + _ROUTING_WORD, text[start:start + 40], re.I)
    return not named or bool(_TECHNICAL_WORDING.search(before) or _TECHNICAL_WORDING.search(after))


def _payment_field_matches(text):
    """Labeled payment identifiers that need no surrounding heading."""
    yield from _PAYMENT_ID.finditer(text)
    for pattern in (_ROUTING_ID, _CARD_ID, _MASKED_PAYMENT_ID, _PAYMENT_SENTENCE_ID):
        for match in pattern.finditer(text):
            if (pattern is _CARD_ID and match.group()[:4].casefold() == "card"
                    and _DEVICE_CARD.search(text, max(0, match.start() - 32), match.start())):
                continue
            if pattern is _ROUTING_ID and _technical_routing(text, match):
                continue
            if "\n" in match.group():
                start = text.rfind("\n", 0, match.start()) + 1
                end = text.find("\n", match.end())
                lines = text[start:end if end >= 0 else len(text)].split("\n")
                if "\t" in lines[0] and "\t" in lines[-1]:
                    continue  # Table columns are bound by position instead.
            yield match
    yield from _international_payment_matches(text)


def _payment_context_matches(text):
    """Yield each payment heading with the generic account fields below it."""
    for context in _PAYMENT_CONTEXT.finditer(text):
        following = text[context.end():context.end() + (220 if context.group("mailing") else 400)]
        if _NEGATED_PAYMENT_CONTEXT.match(following.lstrip(" \t\r\n")):
            continue
        window = "".join(following.splitlines(keepends=True)[:5 if context.group("mailing") else 8])
        fields = tuple(_CONTEXTUAL_PAYMENT_ID.finditer(window))
        if fields:
            yield context.start(), context.end() + fields[-1].end()


def _is_bank_label(line):
    """A label line that by itself belongs to a remittance block."""
    return bool(not _BARE_ROUTING_HEADING.fullmatch(line) and (
        any(heading.fullmatch(line) for heading in (
            _PAYMENT_TABLE_HEADING, _ROUTING_TABLE_HEADING, _ACCOUNT_TABLE_HEADING,
            _IBAN_TABLE_HEADING, _BIC_TABLE_HEADING))
        or _BANK_NAME_HEADING.fullmatch(line)))


def _payment_columns_have_value(text):
    """Find bank labels whose values were extracted as a separate column.

    A two-column remittance block can come out as every label first and every
    value after. Only a complete bank label line starts this check. A generic
    "Account" line also needs a bank heading just above it, and a bare
    "Routing" line needs that heading or another bank label beside it.
    """
    lines = [line for line in (line.strip() for line in text.splitlines()) if line]
    bank = [_is_bank_label(line) for line in lines]
    labels = [known or bool(_BARE_ROUTING_HEADING.fullmatch(line) or _NUMBER_LINE.fullmatch(line)
                            or _OTHER_LABEL.fullmatch(line)) for known, line in zip(bank, lines)]
    heading_until = -1
    for index, line in enumerate(lines):
        context = _PAYMENT_CONTEXT.fullmatch(line)
        if context and not context.group("mailing"):
            following = lines[index + 1] if index + 1 < len(lines) else ""
            if not _NEGATED_PAYMENT_CONTEXT.match(following):
                heading_until = index + 8
        if (_BARE_ROUTING_HEADING.fullmatch(line) and index > heading_until
                and not any((*bank[max(0, index - 1):index], *bank[index + 1:index + 2]))):
            continue
        value = (_ROUTING_TABLE_VALUE if _ROUTING_TABLE_HEADING.fullmatch(line)
                 else _PAYMENT_TABLE_VALUE if _PAYMENT_TABLE_HEADING.fullmatch(line)
                 or (index <= heading_until and _ACCOUNT_TABLE_HEADING.fullmatch(line))
                 else None)
        if value is None:
            continue
        below, stop = index + 1, min(len(lines), index + 17)
        if below < stop and _NUMBER_LINE.fullmatch(lines[below]):
            below += 1  # The label itself wrapped: "Account" / "Number".
        if below == stop or value.fullmatch(lines[below]) or (
                _UNAVAILABLE_VALUE.match(lines[below]) and not any(labels[max(0, index - 1):index])):
            continue  # An ordinary field, or one that says it has no value.
        first = next((number for number in range(below, stop) if not labels[number]), stop)
        for number in range(first, stop):
            # Below the first value, a number under another label is its own.
            if (value.fullmatch(lines[number]) and not _DATE_OR_PHONE.fullmatch(lines[number])
                    and (number == first or bank[number - 1] or not labels[number - 1])):
                return True
    return False


def _fold_payment_text(text):
    """Return joined source text and a same-length copy for matching."""
    # The field rules start lines at "\n"; an uploaded text file may use
    # another single line-break character, such as a lone carriage return.
    text = _OTHER_LINE_BREAK.sub("\n", text)
    # PDF text extraction can split a field heading over two adjacent lines.
    # Join only a recognized two-word heading; never flatten the entire page.
    joined = _SPLIT_PAYMENT_LABEL.sub(r"\1 ", text)
    return joined, joined.translate(_PAYMENT_FOLD)


def _payment_lines(text):
    """Return the numbers of the lines that carry payment fields.

    None means that a value cannot be tied to its own lines.
    """
    if _payment_table_has_value(text) or _payment_columns_have_value(text):
        # A flattened table does not establish which neighboring text or
        # cells carry the financial context. Keep the entire page local.
        return None
    fields = tuple(_payment_field_matches(text))
    # Another field on the same line says nothing about where an IBAN ends.
    whole = {match.start() for match in fields if _whole_iban(match)}
    if any(match.re is _PARTIAL_IBAN_ID and match.start() not in whole for match in fields):
        return None
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    count = len(starts) - 1
    found, opens, closes = set(), set(), {}

    def add(start, stop):
        first, last = bisect_right(starts, start) - 1, bisect_right(starts, max(start, stop - 1)) - 1
        found.update(range(first, last + 1))
        return first, last

    for start, stop in (*(match.span() for match in fields), *_payment_context_matches(text)):
        first, last = add(start, stop)
        opens.add(first)
        closes[last] = min(stop, closes.get(last, stop))
    # A generic account field next to an explicit bank field shares its
    # financial context, whichever of the two is printed first. It can also
    # start behind that field, with only its value on the next line.
    for begin, end in (*((max(0, first - 5), first) for first in opens),
                       *((last + 1, min(count, last + 6)) for last in closes)):
        for match in _CONTEXTUAL_PAYMENT_ID.finditer(text[starts[begin]:starts[end]]):
            add(starts[begin] + match.start(), starts[begin] + match.end())
    for last, stop in closes.items():
        for match in _TRAILING_PAYMENT_ID.finditer(text[stop:starts[min(count, last + 3)]]):
            if stop + match.start() < starts[last + 1]:
                add(stop + match.start(), stop + match.end())
    return found


def source_has_payment_instructions(text):
    """Recognize readable financial identifiers, not a price or OCR clearance."""
    text = _fold_payment_text(text)[1]
    return bool(_PAYMENT_HINT.search(text)) and (
        _payment_table_has_value(text) or _payment_columns_have_value(text)
        or next(_payment_field_matches(text), None) is not None
        or next(_payment_context_matches(text), None) is not None)


def _without_payment_instructions(text):
    """Remove detectable payment blocks from a text-only reader projection.

    Unrelated source lines can remain available for human-reviewed technical
    excerpts. The original stays unchanged, and this makes no claim about
    scanned pixels or about payment forms the detector cannot recognize.
    """
    if not source_has_payment_instructions(text):
        return text
    joined, folded = _fold_payment_text(text)
    found = _payment_lines(folded)
    if not found:
        return ""  # The detector and projector must never disagree open.
    result = "".join(line for number, line in enumerate(joined.splitlines(keepends=True))
                     if number not in found)
    return "" if source_has_payment_instructions(result) else result


def table_has_payment_instructions(columns, rows):
    """Check each row with its headings without joining unrelated records."""
    headings = tuple(str(value or "") for value in columns)
    for row in rows:
        values = tuple(str(value or "") for value in row)
        if source_has_payment_instructions(" | ".join(values)):
            return True
        labeled = "\n".join(f"{heading}: {value}" for heading, value in zip(headings, values))
        if source_has_payment_instructions(labeled):
            return True
    return False


# A short laboratory page can carry a real measurement beside a sign-off.
# Limit this to a labeled pH value (0-14), not a phone number, date or bare number.
_LAB_PH_RESULT = re.compile(
    r"\bph[ \t]*[:=]?[ \t]*(?:\r?\n[ \t]*)?(?:(?:0?[0-9]|1[0-3])(?:\.\d{1,3})?|14(?:\.0{1,3})?)(?![\d./-]|[ \t]+\(?\d)",
    re.I,
)
_SIGNOFF = re.compile(r"\b(?:signature|signed by|authorized by|accepted by|approved by)\b", re.I)
_WRAPPED_NUMBER = re.compile(r"^[ \t]*[+(.\-]?[ \t]*[0-9][0-9 .()\-]{1,}")
_PH_VALUE_ROW = re.compile(r"^[ \t]*(?:pH[ \t]*[:=]?[ \t]*)?[0-9]{1,2}(?:\.[0-9]{1,3})?[ \t]*$", re.I)


def _signed_ph_result(text):
    if not _SIGNOFF.search(text):
        return False
    lines = text.splitlines()
    for match in _LAB_PH_RESULT.finditer(text):
        line_index = text.count("\n", 0, match.end())
        if (line_index + 1 < len(lines)
                and _PH_VALUE_ROW.fullmatch(lines[line_index])
                and _WRAPPED_NUMBER.match(lines[line_index + 1])):
            # Native PDF extraction can wrap a phone number after its leading
            # digit (e.g. "PH: 1\n800 555 0100"); never treat that as a pH reading.
            continue
        return True
    return False


def page_status(text, *, unreadable=False):
    """Proposals only; a readable page still needs a visual client-output check.

    A vendor's own payment block (bank, account or routing lines) does not
    hold a page back: the report prints the vendor's page as it came, as the
    hand-made reports do (#1780, 1 January 2027). Prices still do.
    """
    if contains_price(text):
        return "pricing", "Contains pricing — cannot be included in the client report"
    normalized = " ".join(text.casefold().split())
    if sum(term in normalized for term in _LEGAL_TERMS) >= 2:
        return "legal", "Contract/legal terms — leave out of the monthly report"
    words = [] if content_free(text) else re.findall(r"[A-Za-z]+", text)
    if not words:
        return ("review", "Image or unreadable page — inspect before including") if unreadable else ("blank", "No report content found")
    if _signed_ph_result(text):
        # A result can make the page useful, but a sign-off is not permission
        # to attach it: require the ordinary exact-page visual review first.
        return "review", "Signed result — inspect the original page visually before including"
    if (len(words) < 35
            and _SIGNOFF.search(normalized)
            and not re.search(r"\b(?:work|repair|inspected|finding|result|equipment|service performed)\b", normalized)):
        return "signature", "Signature-only page — leave out of the monthly report"
    return ("review", "Image content needs a visual check") if unreadable else ("technical", "Check relevance and confirm that no pricing is visible")


_WATER_MEASUREMENT_SHAPE = re.compile(
    r"\b" + WATER_MEASUREMENT_LABEL + r"(?=[ \t]*[:=(]|[ \t]+[<>+\-]?[0-9]|[ \t]*$)",
    re.I | re.M,
)


def water_measurement_needs_review(source, page):
    """A broad automatic-inclusion veto, deliberately wider than the suggestion."""
    if source.suffix != ".pdf" or source.classification != "Water treatment":
        return False
    text = source.page_texts[page - 1]
    return bool(_SIGNOFF.search(text) and _WATER_MEASUREMENT_SHAPE.search(text))


_LAB_RESULT_SHAPE = re.compile(
    r"\b(?!pH\b)" + WATER_MEASUREMENT_LABEL + r"(?=[ \t]*[:=(]|[ \t]+[<>+\-]?[0-9]|[ \t]*$)",
    re.I | re.M,
)


def _lab_result_table(text):
    """A lab certificate or dip-slide grid prints its results in a table.

    The narrow detector looks for one "label: value" line, which these rarely
    print, so the page was never offered and a Legionella certificate went
    missing (#1780). A non-pH lab label is enough to offer a readable page
    for the same look at the original; it is never included without that
    review. A bare "PH" stays out because it is also a phone label, and a
    page that needs its picture read is left for the person to choose.
    """
    return bool(_LAB_RESULT_SHAPE.search(text))


def _water_measurement_suggestible(text):
    from app.monthly_report_water_signed_measurement import signed_water_measurement
    lines = text.splitlines()
    if any(_PH_VALUE_ROW.fullmatch(a) and _WRAPPED_NUMBER.match(b)
           for a, b in zip(lines, lines[1:])):
        # Native extraction can wrap a phone after its first short chunk.
        # Do not infer whether these adjacent digits are separate readings.
        return False
    return signed_water_measurement(text)


def source_page_status(source, page):
    """Label an uploaded source item without altering output approval policy."""
    if type(page) is not int or not 1 <= page <= len(source.page_texts):
        raise ValueError("Source page is unavailable.")
    text = source.page_texts[page - 1]
    if source_has_payment_instructions(dict(source.captions).get(page, "")):
        return "pricing", "Caption contains bank or remittance details"
    kind, reason = page_status(text, unreadable=page in source.needs_vision)
    if kind not in {"pricing", "legal"} and numeric_only_page(text):
        return "review", "Only numbers were extracted — inspect the original page before including it"
    if kind == "technical" and water_measurement_needs_review(source, page):
        return "review", "Signed Water measurement needs visual review of the original page"
    if (kind == "signature" and water_measurement_needs_review(source, page)
            and _water_measurement_suggestible(text)):
        return "review", "Signed Water measurement needs visual review of the original page"
    return kind, reason


def page_fingerprint(source, page):
    caption = dict(source.captions).get(page, "")
    text = source.page_texts[page - 1]
    return hashlib.sha256(f"client-pages-v1\0{source.sha256}\0{page}\0{text}\0{caption}".encode()).hexdigest()


# Page kinds the operator may include deliberately despite detection
# (#1245). Pricing is a hard monetary-exclusion block and is never
# overridable; a priced caption blocks every kind.
OVERRIDABLE_PAGE_KINDS = frozenset({"legal", "blank", "signature"})


def page_requires_deliberate_include(source, page):
    """Check the existing explicit-include gate for an exceptional page."""
    if type(page) is not int or not 1 <= page <= len(source.page_texts):
        return False
    text = source.page_texts[page - 1]
    kind, _ = page_status(text, unreadable=page in source.needs_vision)
    return kind in OVERRIDABLE_PAGE_KINDS


def page_include_overridden(source, page):
    """True only for a deliberate-include receipt on the exact page content."""
    if not page_requires_deliberate_include(source, page):
        return False
    return (dict(getattr(source, "client_page_include_overrides", ())).get(page)
            == page_fingerprint(source, page))


def is_near_blank(text):
    """A page with a few words and no work evidence: surface, don't suggest.

    Near-blank pages sometimes carry genuine closing notes, so they are
    neither auto-suggested nor silently dropped — the operator chooses.
    """
    words = re.findall(r"[A-Za-z]+", text)
    if not words or len(words) > 8 or re.search(r"\d", text):
        return False
    normalized = " ".join(text.casefold().split())
    return not re.search(
        r"\b(?:repair|inspected|inspection|finding|defects?|found|completed|"
        r"result|equipment|service performed|tested|passed|replaced|installed|"
        r"checked|measured|verified|operating|limits?|pressure|temperature|"
        r"readings?|values?|pump|motor|valve|filter|damper|fan|boiler|chiller)\b",
        normalized)


def page_allowed(source, page, *, profile=None, destination=None, output_captions=()):
    from app.monthly_report_financial_policy import financial_output_gate
    if not financial_output_gate(source=source, page=page, profile=profile,
                                 destination=destination, output_captions=output_captions).allowed:
        return False
    # A page naming a site outside the report scope keeps its site gate even
    # after a whole-file facility correction; the financial gate above has
    # already established that the page index is valid.
    if profile is not None:
        from app.monthly_report_source_scope import page_site_conflicts
        if page_site_conflicts(source.page_texts[page - 1], profile):
            return False
    return True


def suggested_pages(source):
    suggested = []
    for number, text in enumerate(source.page_texts, 1):
        kind, _ = source_page_status(source, number)
        if water_measurement_needs_review(source, number):
            # A photo beside a signed result needs the same look at the
            # original page that the result already needs, so it is no reason
            # to leave the page out of what is offered for that review.
            if (kind in {"review", "signature"} and _water_measurement_suggestible(text)
                    or kind == "review" and number not in source.needs_vision
                    and _lab_result_table(text)) and not is_near_blank(text):
                suggested.append(number)
            continue
        if (kind == "technical" or kind == "review" and _signed_ph_result(text)) and not is_near_blank(text):
            suggested.append(number)
    return tuple(suggested)


def content_free(text):
    """Glyph junk (stray ligature letters such as "fi") and footer-only text
    such as "Page 3 of 7" carry no report content."""
    footer_free = re.sub(r"\b(?:page|pg)\s*\d+(?:\s*(?:of|/)\s*\d+)?\b", " ", text, flags=re.I)
    return not re.search(r"\d", footer_free) and all(
        w.casefold() in {"fi", "fl", "ff", "ffi", "ffl", "st"} for w in re.findall(r"[A-Za-z]+", footer_free))


def legal_terms_page(text):
    """Contract terms, whether or not they also name an amount (a liability cap)."""
    normalized = " ".join(text.casefold().split())
    return sum(term in normalized for term in _LEGAL_TERMS) >= 2


def read_pages(source):
    """Pages that go into the report on upload, with no step for a person (#1780).

    Every page with read text (its own, OCR's or the AI reader's) does, prices
    included: the section covers a vendor's and keeps ENFRA's own. Blank,
    near-blank, signature-only and contract-terms pages stay in the original.
    """
    result = []
    for number, text in enumerate(source.page_texts, 1):
        kind, _ = source_page_status(source, number)
        # A page of bare numbers was not really read (a footer, or a table
        # without its headings); it keeps its own include step.
        if (kind in {"technical", "review", "pricing"} and text.strip() and not content_free(text)
                and not is_near_blank(text) and not numeric_only_page(text)
                and not (kind == "pricing" and legal_terms_page(text))):
            result.append(number)
    return tuple(result)


def admit_read_pages(source):
    """Select every read page and record that it was admitted automatically.

    The receipt binds the page's exact text and caption, like a person's
    Include, so a later change to either asks again.
    """
    from dataclasses import replace
    pages = read_pages(source)
    if not pages:
        return source
    reviews, excluded = dict(source.client_page_reviews), dict(source.client_page_exclusions)
    # A page a person left out stays out.
    pages = tuple(n for n in pages if excluded.get(n) != page_fingerprint(source, n))
    overrides = dict(source.client_page_include_overrides)
    for number in pages:
        reviews.setdefault(number, page_fingerprint(source, number))
        if page_requires_deliberate_include(source, number):
            # A signed lab result reads as "signed" to the plain page check;
            # its result is what the page is for (#1780).
            overrides.setdefault(number, page_fingerprint(source, number))
    return replace(source, selected_pages=tuple(sorted({*source.selected_pages, *pages})),
                   client_page_reviews=tuple(sorted(reviews.items())),
                   client_page_include_overrides=tuple(sorted(overrides.items())))
