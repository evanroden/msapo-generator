"""Whether a text only says that there is nothing to report.

"No equipment performance issues to report." prints as written. It is not an
issue, so it gets no status and the next month does not carry it on as an open
one. The same goes for proposals, and for the lines of a list ("Chillers: none").

People word this in many ways, so each word is reduced to its kind, one letter,
and the patterns below read that short line. A word that is not listed keeps the
item: "No new issues, but CH-2 still leaks" stays an issue, because losing a real
one is worse than keeping one card too many.
"""
from functools import lru_cache
import re

_WORDS = {
    "N": "no zero 0",
    "Z": "none nil nothing n/a na",
    "J": "or nor /",
    "C": "and &",
    "A": "a an the this these any all both each either every our",
    "W": "with on at in for by of from across within affecting involving regarding",
    # Words before the noun. "P" may also follow it: "No issues remain open".
    "K": """new such more other additional further critical major significant minor notable serious urgent abnormal unusual
        unplanned unscheduled unexpected reportable""",
    "R": "emergency service project repair",
    "P": "current known open outstanding active pending unresolved",
    "B": """performance mechanical electrical plumbing hvac central utility maintenance reliability safety comfort client
        customer occupant patient tenant""",
    "V": """reported noted identified observed found recorded documented encountered experienced discovered detected raised
        logged present required needed""",
    "T": """there are were is was be been have has had do does did we enfra currently presently now today time moment date month months
        period quarter year week cycle reporting past last previous since during over throughout occurred occur exist exists
        existed arose remain remains remained team staff personnel inspection inspections visit visits rounds
        status owner priority severity action actions comment comments remarks notes resolution""",
    "H": """onsite site sites facility facilities hospital hospitals campus campuses plant plants building buildings
        location locations north south east west main""",
    "E": "equipment systems units assets machinery",
    "Y": """chillers boilers towers generators pumps fans ahus rtus vfds motors valves compressors condensers heaters
        exchangers handlers elevators transformers switchgear controls""",
    "X": """system unit asset chiller boiler tower generator pump fan ahu rtu vfd motor valve compressor condenser heater
        exchanger handler elevator transformer bas bms ups""",
    # "No hot water incident" may be about missing hot water, so these need "system" or a colon.
    "U": """chilled hot domestic water steam condensate heating cooling air handling medical gas vacuum compressed exhaust
        ventilation refrigeration lighting power""",
    "O": "operating running ran operated functioning functioned performing performed working worked",
    "M": "normally properly well satisfactorily reliably correctly",
    "G": "operational online functional normal ok okay satisfactory good",
    "D": "down offline inoperable inoperative unavailable failed",
}
_NOUNS = {
    "issue": {"S": """issues problems concerns complaints deficiencies failures faults malfunctions breakdowns incidents
        outages interruptions disruptions exceptions anomalies abnormalities irregularities findings events items alarms""",
              "s": """issue problem concern complaint deficiency failure fault malfunction breakdown incident outage
        interruption disruption exception anomaly abnormality irregularity finding event item downtime"""},
    "proposal": {"S": "proposals quotes quotations estimates bids items",
                 "s": "proposal quote quotation estimate bid item",
                 "V": "submitted issued presented sent provided prepared requested received"},
}
_KINDS = {category: {word: kind for words in (_WORDS, nouns) for kind, listed in words.items()
                     for word in listed.split()} for category, nouns in _NOUNS.items()}

_PROBLEMS = r"(?:(?:known|major|significant|equipment|performance|mechanical|operational) ){0,2}(?:issues?|problems?|incidents?|interruptions?|failures?|faults?|outages?)\b"
_MONTH = (r"(?:january|february|march|april|may|june|july|august|september|october|november|december"
          r"|(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\.?(?= \d))")
_NUMBERS = r"\d{1,3}[a-z]?(?:(?:-|/|, | and | & |, and )\d{1,3}[a-z]?)*\b"
_SPELLINGS = tuple((re.compile(pattern), plain) for pattern, plain in (
    # How the tool itself printed such a card before: "Ongoing - No equipment issues."
    (r"^ ?(?:ongoing|updated|resolved|pending|approved|declined|on hold|not confirmed) - ", ""),
    (rf"\b{_MONTH}(?: \d\d?(?:st|nd|rd|th)?)?(?:,? 20\d\d)?\b|\b\d\d?[/-](?:\d\d?[/-](?:20)?\d\d|20\d\d)\b"
     r"|\bin 20\d\d\b|\bq[1-4](?: 20\d\d)?\b", "today"),
    (r"\bto (?:be )?(?:report|note|list|document|address|discuss|mention)(?:e?d)?\b|\breports? of\b|\b(?:to|as of) date\b"
     r"|\bas of\b|\b(?:this|the)(?: last| previous| prior)? (?:report|writing)\b|\breport(?= (?:period|month|cycle))"
     r"|\bmonth of(?= )", "now"),
    (r"\bnone of (?:the|our|these)\b|\bnot (?:(?:have|had|been|experienced?|encounter(?:ed)?|observed?|noted?|seen?|find|found"
     r"|identif(?:y|ied)|report(?:ed)?|aware of) )?any\b", "no"),  # did not have any issues
    (r"\bof (?:note|significance|importance|interest|concern)\b", "now"),
    (r"\bbrought to (?:our|the) attention\b", "reported"),
    (r"\b(any|all|either|both|each) of(?= )", r"\1"),
    (r"\bno (?:further |additional |corrective |follow-?up )?actions? (?:(?:is|are|was|were) )?(?:required|needed|necessary)\b"
     r"|\bnot applicable\b|\bn\.a\.?(?= |$)", "none"),
    (r"\b(?:action|follow[ -]?up) items\b", "items"),
    (r"\b(?:fire alarm|building automation|nurse call) systems?\b", "system"),
    (r"\bout of (?:service|order)\b|\boff-line\b|\bnon-?operational\b", "offline"),
    (r"\bin (?:normal )?(?:service|operation)\b|\bnormal operations?\b|\bon-line\b", "online"),
    (r"\bout of the ordinary\b", "unusual"),
    (r"\b(?:as (?:expected|designed|intended|normal)|(?:with)?in (?:normal|expected|design) (?:parameters|limits|ranges?)"
     rf"|in good (?:working |operating )?(?:order|condition)|(?:without(?: any)?|with no) {_PROBLEMS})", "normally"),
    (rf"\b(?:had|has|have|experienced|encountered|with)(?: any)? (?={_PROBLEMS})", ""),  # no equipment had issues
    (r"\bpower (?=(?:outage|failure|interruption|disruption)s?\b)", ""),
    (r"\bequipment(?:[ -]related| (?:performance|operations?|reliability))\b", "equipment"),
    (rf"\b(chiller|boiler|tower|generator|pump|fan|ahu|rtu|motor|valve|compressor|heater|exchanger|handler|elevator|unit)"
     rf"s? (?:no\.? ?|#)?{_NUMBERS}", r"\1"),
    (rf"\b[a-z]{{1,5}}-?{_NUMBERS}", "unit"),  # CH-2, AHU1
    (r"\b(building|plant|site|campus) (?:[a-z]|\d{1,3})\b", r"\1"),
    (r"\benergy cent(?:er|re)\b", "plant"),
    (r"\bon-site\b", "onsite"),
    (r" - | ?\(", " : "),
    (r" / ", " ; "),
))
_TOKEN = re.compile(r"n/a|[a-z0-9][\w-]*|[/&,:=.;!?]|\S")
_MARKS = {**dict.fromkeys(".;!?", "."), ",": ",", ":": ":", "=": ":"}


# Every line can be read in one way only. Otherwise a long one would be tried in all ways, which takes minutes.
def _phrase(last):
    """The equipment in the central plant; chillers, boilers and CH-2."""
    words = rf"(?>(?:[KPRBOGHUEYX]|(?<![KPRBOG])A)+(?<=[{last}]))"
    return words, rf"{words}(?:(?:,{words})*,?[JC]{words})?"


(_, _THING), (_WORDS_OF_PLACE, _PLACE) = _phrase("EYX"), _phrase("EYXHU")
_AROUND = rf"(?:T(?:P(?:J?P)?)?|[VAH]|W(?:{_PLACE}|(?!{_WORDS_OF_PLACE})))*"  # are currently open; noted at either site
_NOUN = r"(?:(?:[KPRBOGHV]|U*[EYX])(?:[JC]?(?:[KPRBOGHV]|U*[EYX]))*)?[Ss]"    # known mechanical or chiller issues
_MORE = rf"(?:(?:,{_NOUN})*,?(?:JN?{_NOUN}|CN{_NOUN}|C[KPRBV]*E?S))*"
_CLAUSE = "(?:" + "|".join((
    # Chillers: no known issues, problems or outages were reported; the plant had no failures
    rf"(?>(?:{_THING}|[AHBTUJC]+|[AKPRBOGHV]*[EYX]?S)[TVA]*:)*[THAW]*+(?:{_PLACE})?[TV]*N{_NOUN}{_MORE}P?{_AROUND}",
    # Equipment failure: none reported; Equipment out of service: none
    rf"(?>(?:{_THING}|[AHBTJC]+|[AKPRBOGHV]*(?:[EYX]?S|E?s)|A*[KPRBOGH]*[EY]D)[TVA]*:)*"
    rf"[THAW]*+Z(?:[KP](?:[JC]?[KP])*)?{_AROUND}",
    r"[AKPRBOGHV]*[EYX]?S[TVA]*:N",                                  # Open issues: 0
    rf"[THAW]*+N{_THING}[TV]*D{_AROUND}",                            # No equipment was offline this month
    rf"[THAW]*+(?:{_PLACE})?T*(?::T*)?(?:[OG]M(?:[JC]?M)*|G){_AROUND}",  # All equipment is operating normally
)) + ")"
_BESIDE = rf"(?>[THAW:]++(?=[.,]|$)|{_WORDS_OF_PLACE}(?=[.,]|$))"    # At this time; Site: North Hospital
_STATEMENT = re.compile(rf"(?:[THAW:]*+[.,]++)*+:*+(?>{_CLAUSE}(?=[.,:]|$))"
                        rf"(?:[.,:]++(?>(?:{_CLAUSE}|{_BESIDE})(?=[.,:]|$)))*+[.,:]*")


def _tidy(text):
    """One spelling of quotes, dashes and spaces; a line that starts anew is a new sentence."""
    text = re.sub(r"\s*\n\s*(?=[^\sa-z])", " ; ", text)
    text = re.sub(r"[\")\[\]*_\u201c\u201d]", " ", re.sub(r"[\u2018\u2019]", "'", text))
    return re.sub(r"\s+", " ", re.sub(r"[\u2010-\u2015\u2212]", "-", text)).casefold()


@lru_cache(maxsize=32)
def _sites(names):
    names = sorted({_tidy(name).strip() for name in names} - {""}, key=len, reverse=True)
    return re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)") if names else None


def _kinds(text, category, profile):
    plain = _tidy(text)
    sites = profile and _sites((profile.contract, *(
        name for facility in profile.facilities for name in (facility.title, *facility.aliases))))
    if sites:
        plain = sites.sub("site", plain)
    plain = re.sub(r"'s\b|'", "", plain)
    for pattern, spelled in _SPELLINGS:
        plain = pattern.sub(spelled, plain)
    kinds = _KINDS[category]
    return "".join(_MARKS.get(token) or kinds.get(token, "?") for token in _TOKEN.findall(plain))


def nothing_to_report(text, category="issue", profile=None):
    """Whether this whole text says that there is no issue, or no proposal; ``profile`` knows the site names."""
    if not text.strip() or len(text) > 400:
        return False
    return not re.search(r"[^\W_]", text) or bool(_STATEMENT.fullmatch(_kinds(text, category, profile)))


def nothing_row(row, category="issue", profile=None, aside=()):
    """What a table row says when it reports nothing, else None; ``aside`` columns do not count.

    "North Valley Hospital | None | N/A" says "North Valley Hospital: None". A template row that nobody filled
    in, such as "1 | None | N/A", says "".
    """
    cells = [" ".join(cell.split()) for n, cell in enumerate(row)
             if n not in aside and (n or not re.fullmatch(r"\W*\d{1,3}\W*", cell))]  # "2." only counts the rows.
    said = [cell for cell in cells if nothing_to_report(cell, category, profile)]
    names = [cell.rstrip(" .,:;") for cell in cells if cell and cell not in said]
    words = list(dict.fromkeys(cell for cell in said if re.search("[^Z?.,:]", _kinds(cell, category, profile))))
    if not said or not names and not words:
        return "" if said else None
    text = "; ".join((*(cell.rstrip(" .,;") for cell in words[:-1]), *(words or ["None"])[-1:]))
    text = ", ".join(names) + ": " + text if names else text
    return text if nothing_to_report(text, category, profile) else None
