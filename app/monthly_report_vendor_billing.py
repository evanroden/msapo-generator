"""Whether a text in Accounts Receivable speaks of what a vendor bills.

The section shows what ENFRA bills the client, never a vendor's amounts (#458).
People word those in many ways: "Vendor Acme invoice V-12", "invoice V-12 from the
supplier", "paid $900 to vendor Acme". So each sentence is reduced to the kinds of
its words, one letter each, and the patterns below read that short line.

A sentence that names a vendor and an invoice counts, unless it says that the
invoice is ENFRA's ("ENFRA invoice E-7") or the vendor stands for something else:
"subcontractor labor" is work ENFRA bills itself, and in the client's "vendor
portal" the vendor is ENFRA.
"""
import re

_WORDS = {
    "V": "vendor vendors supplier suppliers subcontractor subcontractors",  # "vendor's" is S
    "E": "enfra we",
    "O": "our",
    "C": "client clients customer customers",
    "I": "invoice invoices inv bill bills",
    "J": "invoiced billed charged quoted",
    "A": """balance balances total totals amount amounts charge charges cost costs fee fees quote quotes credit credits
        retainage retention""",
    "P": "pay pays paid paying payable payment payments owe owes owed remitted",
    "L": "payables",
    "D": "account statement open outstanding unpaid remaining current past overdue final monthly",
    "d": "due",
    "M": "name names company",
    "b": "is are was were be been has have",
    "t": "to",
    "f": "from by",
    "a": "a an the",
    "n": "and or of &",
    "0": "none",
    "W": """service services work labor labour material materials part parts equipment scope hour hours freight delivery
        deliveries coordination support management oversight supervision pass reimbursable reimbursables repair repairs
        visit visits inspection inspections maintenance cleaning testing installation rental rentals travel""",
    "K": """portal network id no number code registration onboarding master profile setup record form system card run
        cutoff deadline list w-9 lien waiver waivers documentation paperwork letter closeout backup insurance certificate
        warranty delay delays error errors issue issues dispute access""",
    # Often capitalized in a table, yet not a vendor's name.
    "o": """action approved at awaiting before called closed complete completed confirmed contact contacted delayed disputed
        finished for hold in late not notified notify on pending per received rejected sent submitted until waiting with""",
}
_KINDS = {word: kind for kind, words in _WORDS.items() for word in words.split()}
_SPELLINGS = tuple((re.compile(pattern, re.I), plain) for pattern, plain in (
    (r"\bsub[\s-]+contractor", "subcontractor"),
    (r"\bsub(?:['\u2019]?s['\u2019]?)?(?=[\s-]+(?:invoice|bill|inv)s?\b)", "subcontractor"),
    (r",(?=\s*(?:co|corp|inc|llc|llp|lp|ltd)\b)", " "),  # Acme, Inc.
    (r"\bn/a\b", "none"),
    (r"(?<=[^\W\d_])-(?=[^\W\d_])|_", " "),  # "vendor-invoice" is two words, "V-12" is one.
))
_TOKEN = re.compile(r"\d+(?:[/,.]\d+)+|[^\W_](?:[\w.'\u2019-]*\w)?|[&:|\t,()/\u2013\u2014\n;!?.-]")
_MARKS = {**dict.fromkeys(":|\t", ":"), **dict.fromkeys("/-\u2013\u2014", "-"), **dict.fromkeys("\n;!?.", ".")}
_ABBREVIATIONS = ("co", "corp", "inc", "inv", "llc", "llp", "lp", "ltd", "no")

_ENFRA_AS_VENDOR = re.compile(r"V:?E|E\(V\)")
_TO_CLIENT = re.compile(r"[IJ]t?a?C")
_ENFRAS = re.compile(r"[EOC]b*[IJ]|Jta?C")
_OTHER = r"(?!\(?(?:[WKL]|PK))"
_VENDOR = re.compile(rf"V(?!#){_OTHER}|S{_OTHER}")
_VENDORS_AMOUNT = re.compile("|".join((
    r"(?:^|[-:,(])VM?:(?!0)",                             # Vendor: Acme
    r"^f?[aO]*V[Ns][Nns]*(?:$|:|[-,(]?#)|^f[aO]*V$",      # Vendor Acme; Vendor Acme - $900; from the vendor
    r"^N[Nn]*[-,][aO]*V$|\(V\)",                          # Acme, our supplier; Acme (vendor)
    r"[VS][Nns]{0,8}[Dd]*A|^V[Nns]{0,8},[Dd]*A",          # vendor Acme balance; vendor's outstanding balance
    r"^V[Nns]*(?:P(?!K)|L)|(?:V[Ns]|S)[Nns]{0,8}D*P",     # Vendors owed; vendor Acme's final payment
    r"[VS][Wn]{1,4}I",                                    # vendor materials invoice
    rf"P[b#sTtanO]*[VS]{_OTHER}",                         # paid $900 to the vendor
    rf"(?:[A#s]b?D*dt?|Dt)a?O?[VS]{_OTHER}",              # $900 is due to the vendor; outstanding to vendors
)))
_HEADING = re.compile(r"V(?:[-n(]*[VM]\)?)*:?")


def _kind(word):
    plain = re.sub(r"['\u2019]s?$", "", word.casefold())
    kind = _KINDS.get(plain)
    if kind == "V" and plain != word.casefold():
        return "S"
    if kind is None and not any(map(str.isalpha, word)):
        return "T" if "/" in word else "s" if len(word) < 3 else "#"  # A date; "Vendor 2"; an amount.
    return kind or ("N" if word[0].isupper() or any(map(str.isdigit, word)) else "o")


def _sentences(text):
    """Each line and sentence as the kinds of its words, with the punctuation that matters."""
    for pattern, plain in _SPELLINGS:
        text = pattern.sub(plain, text)
    kinds, word = [], ""
    for token in _TOKEN.findall(text):
        mark = _MARKS.get(token, token if token in ",()" else "")
        if not mark:
            word = token
            kinds.append(_kind(token))
        elif token != "." or word.casefold() not in _ABBREVIATIONS:
            kinds.append(mark)
    return "".join(kinds).split(".")


def names_vendor_billing(text):
    for kinds in _sentences(text):
        kinds = _ENFRA_AS_VENDOR.sub("E", kinds)
        vendor = _VENDOR.search(kinds)
        first = vendor.start() if vendor else len(kinds)
        # Before any vendor is named, "invoice to the client" is ENFRA's.
        unclaimed = _ENFRAS.sub("e", _TO_CLIENT.sub("e", kinds[:first]) + kinds[first:])
        if _VENDORS_AMOUNT.search(kinds) or vendor and re.search("[IJ]", unclaimed):
            return True
    return False


def is_vendor_heading(text):
    """A column heading or row label over vendors: Vendor; Vendor / Supplier; Subcontractor name."""
    return any(_HEADING.fullmatch(kinds) for kinds in _sentences(text))
