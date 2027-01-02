"""Strict, bounded source-page facts; independent of model and UI availability.

New AI facts bind to immutable source bytes and to the exact extracted page
revision. Older human/pasted facts remain readable without implicit migration.
"""
from __future__ import annotations

from hashlib import sha256
import re


_NEGATION = re.compile(
    r"\b(?:not|no|never|without|unable|failed|didn['’]t|wasn['’]t|hasn['’]t|"
    r"couldn['’]t|wouldn['’]t|cannot|can't)\b", re.I
)
_PLANNED = re.compile(
    r"\b(?:scheduled|pending|planned|proposed|recommended|awaiting|anticipated)\b", re.I
)
_APPROX = re.compile(
    r"\b(?:about|approx\.?|approximately|roughly|estimated|around|"
    r"at least|at most|up to|more than|less than|between)\b|~(?=\s*\d)", re.I
)
_MONTH_NAMES = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b", re.I
)
_UNITS = (
    "psig", "psia", "psi", "gpm", "cfm", "fpm", "rpm", "kwh", "mwh", "kw", "mw",
    "btu", "btuh", "mbh", "tons", "ton", "ppm", "pct", "kva", "kvah",
    "vac", "vdc", "amps", "amp", "kvar", "sqft", "gal", "lbs",
    "mm", "cm", "ft", "lb", "hz", "hp", "hr", "hrs", "min", "mins", "v", "w",
    "%", "°f", "°c",
)
_UNIT_RE = re.compile(
    r"(?<![\w.])([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*("
    + "|".join(re.escape(u) for u in _UNITS)
    + r")(?![\w])", re.I
)


def page_digest(page_text: str) -> str:
    return sha256(page_text.encode("utf-8")).hexdigest()


def verify_claim_qualifiers(text: str, quote: str, *,
                            explicit_exception: bool = False) -> None:
    """Prevent a concise reader summary from changing source epistemic status.

    A readings summary naming an explicit exception ("all within range
    except conductivity at 2400 uS/cm") already accounts for the adverse
    reading's negation, so it need not repeat "not" -- but only when
    every negation in the evidence belongs to a result claim; an
    unrelated negated finding still has to be kept (#1819).
    """
    if _NEGATION.search(quote) and not _NEGATION.search(text) and not (
            explicit_exception
            and _negation_only_in_result_claims(quote)):
        raise ValueError("A suggested fact lost source negation; no facts were accepted.")
    if _PLANNED.search(quote) and not _PLANNED.search(text):
        raise ValueError("A suggested fact lost scheduled/pending source status; no facts were accepted.")
    if _APPROX.search(quote) and re.search(r"\d", text) and not _APPROX.search(text):
        raise ValueError("A suggested fact lost an approximate source quantity; no facts were accepted.")
    # A summary may omit dates held in the date field, but it may not
    # introduce a different month or year absent from its exact quote.
    stated_months = {m[:3].lower() for m in _MONTH_NAMES.findall(text)}
    cited_months = {m[:3].lower() for m in _MONTH_NAMES.findall(quote)}
    stated_years = set(re.findall(r"\b(?:19|20)\d{2}\b", text))
    cited_years = set(re.findall(r"\b(?:19|20)\d{2}\b", quote))
    if stated_months - cited_months or stated_years - cited_years:
        raise ValueError("A suggested fact changed a source date qualifier; no facts were accepted.")
    quote_units = {(n.replace(",", ""), u.casefold()) for n, u in _UNIT_RE.findall(quote)}
    text_units = {(n.replace(",", ""), u.casefold()) for n, u in _UNIT_RE.findall(text)}
    for _, unit in text_units - quote_units:
        # Preserve an already cited unit when the source expressed its number
        # in words ("five point two psi" -> "5.2psi"). Quantity equivalence
        # itself is separately enforced by normalize_facts.numbers().
        if not re.search(r"(?<![a-z])" + re.escape(unit) + r"(?![a-z])", quote, re.I):
            raise ValueError("A suggested fact changed a source engineering unit; no facts were accepted.")
    for amount, _unit in quote_units:
        if re.search(r"(?<![\d.])" + re.escape(amount) + r"(?![\d.])", text) and not any(
            n == amount for n, _ in text_units
        ):
            raise ValueError("A suggested fact omitted a source engineering unit; no facts were accepted.")


# A model may cite a real, accurately quoted inspection yet fabricate a repair
# in its final prose. These completion assertions require the same affirmative
# action in at least one cited fact AND its own source excerpt.
_COMPLETED_ASSERTIONS = (
    re.compile(r"\breplaced\b", re.I),
    re.compile(r"\brepaired\b", re.I),
    re.compile(r"\bcompleted\b", re.I),
    re.compile(r"\bresolved\b", re.I),
    re.compile(r"\binstalled\b", re.I),
    re.compile(r"\brestored\b", re.I),
    re.compile(r"\bcommissioned\b", re.I),
    re.compile(r"\bfixed\b", re.I),
    re.compile(r"\bcleaned\b", re.I),
    re.compile(r"\bcorrected\b", re.I),
    re.compile(r"\bserviced\b", re.I),
    re.compile(r"\badjusted\b", re.I),
    re.compile(r"\bflushed\b", re.I),
    re.compile(r"\breturned to service\b", re.I),
    re.compile(r"\bback in (?:service|operation)\b", re.I),
    re.compile(r"\bnow (?:operational|working|in service)\b", re.I),
)

_FUTURE = re.compile(
    r"\b(?:will|shall|to be|next visit|upcoming)\b", re.I)


# A comma between digits is a thousands separator ("2,400 uS/cm"), not
# a clause boundary: splitting there breaks the quantity into 2 and 400
# before _numbers_in can normalize it (#1821).
_CLAUSE_BOUNDARY = re.compile(r"[;\n]|(?<!\d),|,(?!\d)|\.(?=\s|$)")


def _clause_bounds(text: str, match) -> tuple[int, int]:
    start = 0
    end = len(text)
    for boundary in _CLAUSE_BOUNDARY.finditer(text):
        if boundary.end() <= match.start():
            start = boundary.end()
        elif boundary.start() >= match.end():
            end = boundary.start()
            break
    return start, end


def _clause_around(text: str, match) -> str:
    """The comma/semicolon clause holding a match, on both sides of it.

    A decimal point ("1.2 ppm") is not a sentence boundary.
    """
    start, end = _clause_bounds(text, match)
    return text[start:end]


_COORDINATION = re.compile(r"\b(?:and|but|yet)\b|&", re.I)


def _assertion_prefix(text: str, match) -> str:
    """Text governing a match: its clause prefix, from the last
    coordinated segment ("no faults remained and the pump was repaired"
    is governed by "the pump was", not by the earlier "no")."""
    start, _ = _clause_bounds(text, match)
    prefix = text[start:match.start()]
    segment = None
    for boundary in _COORDINATION.finditer(prefix):
        segment = boundary
    return prefix[segment.end():] if segment else prefix


# Words that can sit between a shared auxiliary and the coordinated verb
# it governs ("will be cleaned, inspected and serviced").
_AUXILIARY_CHAIN = frozenset({
    "also", "anticipated", "are", "awaiting", "be", "been", "being",
    "finally", "fully", "had", "has", "have", "is", "just", "never",
    "not", "now", "pending", "planned", "properly", "proposed",
    "recommended", "scheduled", "shall", "still", "subsequently", "then",
    "thoroughly", "to", "unable", "was", "were", "will", "would",
    "already", "again", "can't", "cannot", "hasn't", "haven't", "isn't",
    "aren't", "wasn't", "weren't", "won't",
})
_BARE_SEGMENT = re.compile(
    r"^\s*(?:(?:also|then|subsequently|finally|fully|properly|thoroughly|"
    r"again|now)\s+)*$", re.I)
_PARTICIPLE = re.compile(r"^[a-z]+(?:ed|en)$", re.I)


def _shared_coordinated_auxiliary(text: str, match):
    """Auxiliary governing a bare coordinated verb, if it has none of its own.

    "The tower will be cleaned and serviced" shares "will be" across both
    verbs; discarding it at "and" would read "serviced" as completed work.
    A segment establishing its own subject/tense ("and the pump was
    repaired", "and will be serviced") returns None and is judged alone.
    Returns (future_or_planned, negated, past).
    """
    # Sentence bounds, not comma clauses: a coordinated list ("will be
    # cleaned, inspected and serviced") shares its auxiliary across commas.
    start = 0
    for boundary in re.finditer(r"[;\n]|\.(?=\s|$)", text[:match.start()]):
        start = boundary.end()
    prefix = text[start:match.start()]
    # Commas and "or" coordinate list items too: the middle verb of
    # "will be inspected, cleaned and serviced" shares the auxiliary
    # just as the last one does (#1819).
    boundaries = list(re.finditer(
        r"\b(?:and|but|yet|or)\b|&|,", prefix, re.I))
    if not boundaries or not _BARE_SEGMENT.match(prefix[boundaries[-1].end():]):
        return None
    before = prefix[:boundaries[-1].start()].rstrip(" ,")
    # A multi-word assertion can be the previous coordinated verb.
    phrase = re.search(r"\b(?:returned to service|back in (?:service|operation))\s*$",
                       before, re.I)
    if phrase:
        before = before[:phrase.start()]
    words = re.findall(r"[A-Za-z']+|,|&", before)
    if not words or not (phrase or _PARTICIPLE.match(words[-1])):
        return None
    chain = []
    for word in reversed(words if phrase else words[:-1]):
        lowered = word.casefold()
        if lowered in _AUXILIARY_CHAIN:
            chain.append(lowered)
        elif word in {",", "&"} or lowered in {"and", "but", "yet", "or"} \
                or _PARTICIPLE.match(word):
            continue  # earlier coordinated participles share the auxiliary
        else:
            break
    if not chain:
        return None
    ordered = list(reversed(chain))
    future = bool({"will", "shall", "would", "scheduled", "planned",
                   "pending", "proposed", "recommended", "awaiting",
                   "anticipated"} & set(chain)) or any(
        pair == ("to", "be") for pair in zip(ordered, ordered[1:]))
    # "was not cleaned but serviced" contrasts the negation away; a plain
    # "and" shares it.
    negated = bool({"not", "never", "unable", "can't", "cannot", "hasn't",
                    "haven't", "isn't", "aren't", "wasn't", "weren't",
                    "won't"} & set(chain)) \
        and boundaries[-1].group().casefold() in {"and", "&", ",", "or"}
    past = bool({"was", "were", "has", "have", "had"} & set(chain))
    return future, negated, past


_GOVERNING_CHAIN = frozenset({
    "also", "are", "be", "been", "being", "finally", "fully", "is",
    "just", "later", "now", "properly", "shall", "shortly", "soon",
    "still", "then", "thoroughly", "to", "was", "were", "will", "yet",
})


def _marker_governs(prefix: str, pattern) -> bool:
    """A planned/future marker governs only the predicate it leads into.

    "Scheduled maintenance completed" asserts completed work: the
    adjective sits in the subject, with a noun between it and the verb.
    "Maintenance is scheduled to be completed" does not: only auxiliary
    chain words stand between the marker and the completion verb (#1821).
    """
    for marker in pattern.finditer(prefix):
        words = re.findall(r"[A-Za-z']+", prefix[marker.end():])
        if all(word.casefold() in _GOVERNING_CHAIN
               or word.casefold().endswith("ly") for word in words):
            return True
    return False


def _deferred_governs(prefix: str) -> bool:
    """A planning marker deferring the assertion through intervening words.

    "The motor is awaiting parts before it can be repaired" and "The
    pump is scheduled to have its motor replaced" are deferred work:
    the marker is the predicate (an auxiliary stands before it) or an
    infinitive/modal chain leads from it to the verb, even though
    object words sit between marker and verb (#1821). A scheduling
    adjective in the subject ("Scheduled maintenance completed") and
    a marker merely coordinated with the verb ("was scheduled and
    repaired") do not defer it.
    """
    for pattern in (_PLANNED, _FUTURE):
        for marker in pattern.finditer(prefix):
            before = prefix[:marker.start()]
            after = prefix[marker.end():]
            if re.fullmatch(r"\s*(?:and|but|yet|or|,|&)\s*", after, re.I):
                continue
            if re.search(
                    r"\b(?:is|are|was|were|be|been|being|remains?|remained|"
                    r"stays?|stood|stands?)\s+(?:still\s+|currently\s+)?$",
                    before, re.I):
                return True
            if re.search(
                    r"\b(?:to\s+(?:be|have)|can\s+be|could\s+be|will\s+be|"
                    r"shall\s+be|must\s+be)\b", after, re.I):
                return True
    return False


def _asserted_completed(text: str, assertion) -> bool:
    # Only positive completed assertions need completed-work proof. A linked
    # negative outcome ("no repair was completed") must not be converted to
    # success or rejected merely because the verb "completed" occurs, and a
    # future/planned follow-up ("the tower will be repaired next visit",
    # "a replacement is planned") is not a completion assertion on either
    # side: preserving it in a summary needs no completed evidence (#1812).
    # Negation and planned/future markers govern the assertion only when
    # they precede it in its own segment: a trailing finding ("the pump
    # was repaired and no faults remained") does not negate the repair.
    for match in assertion.finditer(text):
        prefix = _assertion_prefix(text, match)
        shared = _shared_coordinated_auxiliary(text, match)
        if _NEGATION.search(prefix) or (shared and shared[1]):
            continue
        past = re.search(r"\b(?:was|were|been)(?:\s+\w+ly)?\s*$",
                         text[:match.start()], re.I)
        _, clause_end = _clause_bounds(text, match)
        trailing = _COORDINATION.split(text[match.end():clause_end],
                                        maxsplit=1)[0]
        if shared and shared[0]:
            continue  # shared future/planned auxiliary: not completed yet
        # A trailing future-visit reference suppresses the assertion only
        # when it times the action itself ("repaired at/by the next
        # visit", "repaired next visit"). A completion merely ahead of
        # that visit ("completed the repair ahead of the next visit")
        # is past work and needs completed evidence (#1821).
        trailing_future = re.search(
            r"^\s*(?:next visit|upcoming\b)"
            r"|\b(?:at|by|during|on|after)\s+(?:the\s+)?"
            r"(?:next visit|upcoming\b)", trailing, re.I)
        if past or (shared and shared[2]) or not (
                _marker_governs(prefix, _PLANNED)
                or _marker_governs(prefix, _FUTURE)
                or _deferred_governs(prefix)
                or trailing_future):
            return True
    return False


def verify_draft_outcomes(text: str, facts) -> None:
    for assertion in _COMPLETED_ASSERTIONS:
        if not _asserted_completed(text, assertion):
            continue
        if not any(
            _asserted_completed(fact.text, assertion)
            and _asserted_completed(fact.quote, assertion)
            for fact in facts
        ):
            raise ValueError(
                "A draft asserted unsupported completed work or resolution; "
                "the cited quotation does not confirm that outcome."
            )


def verify_completed_claims(text: str, evidence) -> None:
    """Reject completed-work claims the cited evidence does not assert.

    For authored wording grounded only by cited passages (a readings
    summary, #1798): every completion assertion in the text must be
    asserted, unnegated and not merely planned or future, in at least
    one cited evidence passage.
    """
    passages = tuple(evidence)
    for assertion in _COMPLETED_ASSERTIONS:
        if not _asserted_completed(text, assertion):
            continue
        if not any(_asserted_completed(passage, assertion)
                   for passage in passages):
            raise ValueError(
                "Suggested wording asserted completed work absent from "
                "its cited evidence.")


# A readings summary states an overall result plus exceptions, so its
# result polarity must be grounded in the cited readings: evidence that a
# reading was within range never supports "dangerously out of range", and
# an invented exception or all-clear is a reversal, not a summary (#1812).
_RESULT_CLAIMS = (
    (re.compile(r"\bno exceptions?\b", re.I), True),
    (re.compile(r"\b(?:out of|outside(?: of)?) (?:the )?"
                r"(?:range|limits?|specification|spec|tolerance)\b", re.I), False),
    (re.compile(r"\b(?:above|below|exceed(?:s|ed|ing)?) (?:the )?"
                r"(?:limit|range|specification|spec|tolerance)\b", re.I), False),
    (re.compile(r"\bwithin (?:the )?(?:normal )?"
                r"(?:range|limits?|specification|spec|tolerance)\b", re.I), True),
    (re.compile(r"\bin range\b", re.I), True),
    # "normal" / "within normal limits" is the common positive result;
    # the lookbehind keeps the within-normal phrase one claim, and
    # \b keeps "abnormal" (negative, below) from matching here (#1821).
    (re.compile(r"(?<!within )(?<!within the )\bnormal\b", re.I), True),
    (re.compile(r"\bmeets? (?:the )?(?:requirements?|specification|spec|"
                r"limits?)\b", re.I), True),
    (re.compile(r"\bun-?satisfactory\b|\bun-?acceptable\b|\babnormal\b|"
                r"\bnon-?compliant\b|\bnon-(?:satisfactory|acceptable)\b|"
                r"\bdangerously\b", re.I), False),
    # The lookbehinds keep a hyphenated negative ("non-compliant") from
    # also matching the positive word after its hyphen: one result, one
    # polarity.
    (re.compile(r"(?<!non-)(?<!un-)\b(?:satisfactory|acceptable|compliant)\b",
                re.I), True),
    (re.compile(r"\bfailed\b", re.I), False),
    (re.compile(r"\bpassed\b", re.I), True),
)
_EXCEPTION = re.compile(r"\bexcept(?:ion|ions)?\b", re.I)


def has_summary_exception(text: str) -> bool:
    """The summary names an exception (not an all-clear "no exceptions")."""
    return bool(_EXCEPTION.search(text)) and not re.search(
        r"\bno exceptions?\b", text, re.I)


def _negation_only_in_result_claims(quote: str) -> bool:
    """Every negated segment of the evidence is a reading result claim."""
    for segment in re.split(
            _CLAUSE_BOUNDARY.pattern + "|" + _COORDINATION.pattern,
            quote, flags=re.I):
        if _NEGATION.search(segment) and not any(
                pattern.search(segment) for pattern, _ in _RESULT_CLAIMS):
            return False
    return True
_UNIVERSAL = re.compile(r"\b(?:all|every|each)\b", re.I)
_NUMBER_TOKEN = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w.])")


def _numbers_in(text: str) -> set:
    return {n.replace(",", "") for n in _NUMBER_TOKEN.findall(text)}


def _result_claims(text: str):
    """(polarity, clause, numbers, sentence, start) for each claim.

    Negation in the claim's own segment flips polarity, computed from
    the pattern's original value for every match. A result clause with
    no number of its own ("Chlorine measured 1.2 ppm; result was within
    range") is tied to the numbered reading clauses before it, stopping
    at any clause that carries a result of its own, so a claim can
    never borrow another reading's opposite result.
    """
    claims = []
    for pattern, base_polarity in _RESULT_CLAIMS:
        for match in pattern.finditer(text):
            # The claim's own coordinated segment, so two readings joined
            # by "and" in one clause keep their own numbers and results.
            start, end = _clause_bounds(text, match)
            for boundary in _COORDINATION.finditer(text, start, end):
                if boundary.end() <= match.start():
                    start = boundary.end()
                elif boundary.start() >= match.end():
                    end = boundary.start()
                    break
            clause = text[start:end]
            # An exception named after the claim ("All readings were
            # within range except conductivity") is not this claim's
            # subject; trim it so subject binding reads the claim
            # itself. A claim inside the exception keeps its subject.
            marker = _EXCEPTION.search(clause, match.end() - start)
            if marker:
                clause = clause[:marker.start()]
            polarity = (not base_polarity
                        if _NEGATION.search(_assertion_prefix(text, match))
                        else base_polarity)
            # The sentence (semicolon/period bounds; decimals are not
            # boundaries) carries an explicit exception that may sit in
            # a neighbouring comma clause: "All readings were within
            # range, with the exception of conductivity at 2400 uS/cm."
            sent_start, sent_end = 0, len(text)
            for boundary in re.finditer(r"[;\n]|\.(?=\s|$)", text):
                if boundary.end() <= match.start():
                    sent_start = boundary.end()
                elif boundary.start() >= match.end():
                    sent_end = boundary.start()
                    break
            numbers = _numbers_in(clause)
            # Subject context: segments before the claim in its sentence,
            # stopping at a segment carrying a result of its own, so
            # "Conductivity measured 2400 uS/cm and was not within range"
            # keeps conductivity as the adverse reading's subject for
            # exception binding (#1821). Context numbers join the
            # claim's own: a shared-predicate claim ("Chlorine at
            # 1.2 ppm and conductivity at 2400 uS/cm were normal")
            # carries both subjects, so it must carry both values for
            # subject/measurement/polarity binding.
            context = []
            # Context may cross a semicolon ("Chlorine measured 1.2 ppm;
            # result was within range") but not a sentence end.
            ctx_start = 0
            for boundary in re.finditer(r"\n|\.(?=\s|$)",
                                        text[:match.start()]):
                ctx_start = boundary.end()
            for segment in reversed(re.split(
                    _CLAUSE_BOUNDARY.pattern + "|"
                    + _COORDINATION.pattern, text[ctx_start:start],
                    flags=re.I)):
                if not segment.strip():
                    continue
                if any(result.search(segment)
                       for result, _ in _RESULT_CLAIMS):
                    break
                if _EXCEPTION.search(segment):
                    # "Except conductivity at 2400 uS/cm, all readings
                    # were within range": the excepted subject is not
                    # the overall claim's subject.
                    break
                context.append(segment)
                numbers |= _numbers_in(segment)
            if context:
                clause = clause + " " + " ".join(reversed(context))
            claims.append((polarity, clause, frozenset(numbers),
                           text[sent_start:sent_end], match.start()))
    return claims


def _subject_words(clause: str) -> set:
    """Analyte/equipment words naming a reading, minus result framing."""
    return {_stem(word) for word in _WORD.findall(clause)
            if len(word) >= 3
            and word.casefold() not in _SUMMARY_FRAMING}


def verify_result_claims(text: str, evidence) -> None:
    """Reject summary result/exception claims the cited readings reverse."""
    cited = [claim for passage in evidence
             for claim in _result_claims(passage)]
    cited_polarities = {polarity for polarity, *_ in cited}
    summary = _result_claims(text)
    for polarity, clause, numbers, sentence, start in summary:
        if polarity not in cited_polarities:
            raise ValueError(
                "Suggested summary reversed a cited reading result.")
        # A claim naming a subject must match that subject's own cited
        # result, even unnumbered and non-universal: evidence "Chlorine
        # was abnormal. Conductivity was normal." never supports
        # "Chlorine readings were normal" (#1821). Every subject word
        # the evidence itself names as a reading subject must appear
        # under a cited claim of this polarity; subjectless claims and
        # words the evidence never made a subject are left to the
        # polarity and shape checks.
        subjects = _subject_words(clause)
        cited_subjects = set().union(*(
            _subject_words(claim[1]) for claim in cited)) \
            if cited else set()
        if subjects:
            same_subjects = set().union(*(
                _subject_words(claim[1]) for claim in cited
                if claim[0] is polarity)) if polarity in cited_polarities \
                else set()
            if (subjects & cited_subjects) - same_subjects:
                raise ValueError(
                    "Suggested summary reversed a cited reading result.")
        # A claim tied to a numbered reading must match that reading's own
        # result, not another reading's ("conductivity at 2400 was within
        # range" when 2400 was the exception). Subject, measurement and
        # polarity bind to the same cited reading: chlorine abnormal at
        # 1.2 ppm plus bromine normal at 1.2 ppm never supports chlorine
        # normal at 1.2 ppm, even when chlorine was normal at another
        # value (#1821). A sentence naming an exception carries the
        # exception's number beside the overall result, so it is exempt.
        if numbers and not _EXCEPTION.search(sentence):
            named = subjects & cited_subjects

            def _same_reading(subject=None):
                return any(
                    cited_polarity == polarity
                    and numbers & cited_numbers
                    and (subject is None
                         or subject in _subject_words(cited_clause))
                    for cited_polarity, cited_clause, cited_numbers, *_
                    in cited)

            if named:
                grounded = all(_same_reading(subject)
                               for subject in named)
            else:
                grounded = _same_reading()
            if not grounded:
                raise ValueError(
                    "Suggested summary reversed a cited reading result.")
        # An all-clear (or all-failed) overall claim cannot stand over
        # cited readings of the opposite result -- unless the sentence
        # explicitly excepts them: "All readings were within range
        # except conductivity at 2400 uS/cm, which was not within
        # range" is faithful, not an unsupported all-clear (#1812).
        # The exception must account for every opposite cited reading:
        # by the numbers it names or by opposite result claims in the
        # same sentence. An exception naming a different numbered
        # reading accounts for nothing.
        # The universal word governs the sentence's first result claim;
        # a later opposite claim in the same sentence is the exception
        # itself, not another universal claim.
        first_in_sentence = start == min(
            other_start for *_, other_sentence, other_start in summary
            if other_sentence == sentence)
        if first_in_sentence and _UNIVERSAL.search(sentence) \
                and (not polarity) in cited_polarities:
            opposite = [claim for claim in cited
                        if claim[0] is not polarity]
            accounted = set()
            exception_subjects = set()
            named_exception = False
            for marker in _EXCEPTION.finditer(sentence):
                # Thousands separators do not end the exception segment:
                # "except conductivity at 2,400 uS/cm" names 2400 whole.
                segment = re.split(r";|(?<!\d),|,(?!\d)",
                                   sentence[marker.end():],
                                   maxsplit=1)[0]
                accounted |= _numbers_in(segment)
                exception_subjects |= _subject_words(segment)
                named_exception = named_exception or bool(
                    re.search(r"[A-Za-z]{3,}", segment))
            opposite_claim = False
            opposite_subjects = set()
            for other_polarity, other_clause, other_numbers, \
                    other_sentence, _ in summary:
                if other_polarity is not polarity \
                        and other_sentence == sentence:
                    opposite_claim = True
                    accounted |= other_numbers
                    opposite_subjects |= _subject_words(other_clause)
            # A named exception must name the adverse reading, not merely
            # contain words: "except chlorine" over evidence that chlorine
            # was in range and conductivity out reverses the exception
            # and conceals the actual adverse parameter (#1821). Every
            # opposite cited reading must be accounted for, by its
            # numbers or by its subject named in the exception or the
            # opposite claim; naming a subject that belongs only to a
            # same-polarity reading accounts for nothing.
            named_subjects = exception_subjects | opposite_subjects
            same_subjects = set().union(*(
                _subject_words(claim[1]) for claim in cited
                if claim[0] is polarity)) if any(
                    claim[0] is polarity for claim in cited) else set()
            adverse_subjects = set().union(*(
                _subject_words(claim[1]) for claim in opposite)) \
                if opposite else set()
            wrong_named = bool(
                named_subjects & (same_subjects - adverse_subjects))
            every_opposite_accounted = all(
                (claim[2] and claim[2] & accounted)
                or (_subject_words(claim[1]) & named_subjects)
                or (not claim[2] and not _subject_words(claim[1])
                    and (named_exception or opposite_claim))
                for claim in opposite)
            if wrong_named or not every_opposite_accounted:
                raise ValueError(
                    "Suggested summary reversed a cited reading result.")
    # Naming an exception requires a cited reading that is one.
    if _EXCEPTION.search(text) and not re.search(
            r"\bno exceptions?\b", text, re.I) and False not in cited_polarities:
        raise ValueError(
            "Suggested summary invented an exception to its cited readings.")


# A summary measurement is grounded only as a whole: analyte, value and
# unit together against the same cited reading. Grounding each part
# independently lets "Chlorine readings were normal at 2400 ppm" borrow
# conductivity's 2400 and chlorine's ppm from separate passages (#1821).
_MEASUREMENT_UNITS = {
    "ppm": "ppm", "ppb": "ppb", "mg/dl": "mg/dl", "mg/l": "mg/l",
    "ug/l": "ug/l", "µg/l": "ug/l", "g/l": "g/l", "us/cm": "us/cm",
    "µs/cm": "us/cm", "ms/cm": "ms/cm", "ntu": "ntu",
    "degrees fahrenheit": "°f", "degree fahrenheit": "°f",
    "degrees celsius": "°c", "degree celsius": "°c",
    "°f": "°f", "°c": "°c", "psi": "psi", "psig": "psig",
    "psia": "psia", "kpa": "kpa", "bar": "bar", "gpm": "gpm",
    "l/min": "l/min", "cfm": "cfm", "fpm": "fpm", "rpm": "rpm",
    "kwh": "kwh", "mwh": "mwh", "kw": "kw", "kilowatts": "kw",
    "kilowatt": "kw", "mw": "mw", "btuh": "btuh", "btu": "btu",
    "mbh": "mbh", "tons": "ton", "ton": "ton", "pct": "%",
    "percent": "%", "%": "%", "kva": "kva", "kvah": "kvah",
    "vac": "vac", "vdc": "vdc", "volts": "v", "volt": "v", "v": "v",
    "amps": "amp", "amp": "amp", "amperes": "amp", "ampere": "amp",
    "kvar": "kvar", "sqft": "sqft", "gallons": "gal", "gallon": "gal",
    "gal": "gal", "lbs": "lb", "lb": "lb", "pounds": "lb",
    "pound": "lb", "millimeters": "mm", "millimeter": "mm", "mm": "mm",
    "centimeters": "cm", "centimeter": "cm", "cm": "cm",
    "meters": "m", "meter": "m", "feet": "ft", "foot": "ft", "ft": "ft",
    "inches": "in", "inch": "in", "in.": "in", "hz": "hz",
    "hertz": "hz", "hp": "hp", "hrs": "hr", "hr": "hr",
    "hours": "hr", "hour": "hr", "mins": "min", "min": "min",
    "minutes": "min", "minute": "min", "watts": "w", "watt": "w",
    "w": "w", "cells": "cells", "cell": "cells",
}
_MEASUREMENT = re.compile(
    r"(?<![\w.])([+-]?\d[\d,]*(?:\.\d+)?)(?![\w])\s*("
    + "|".join(re.escape(unit) for unit in sorted(
        _MEASUREMENT_UNITS, key=len, reverse=True))
    + r")?(?![a-z])", re.I)
_UNIT_WORDS = frozenset(
    word for unit in _MEASUREMENT_UNITS
    for word in re.findall(r"[a-z]+", unit))
_COUNT_NOUNS = frozenset({
    "reading", "readings", "sample", "samples", "test", "tests",
    "visit", "visits", "day", "days", "page", "pages"})


def _measurement_subjects(segment: str) -> set:
    subjects = {word for word in _subject_words(segment)
                if word not in _UNIT_WORDS
                and word not in {"recorded", "reported", "concentration"}}
    if re.search(r"\bph\b", segment, re.I):
        subjects.add("ph")
    return subjects


def _measurements(text: str):
    """(value, unit, subjects, bare_eligible) for each stated quantity.

    Subjects come from the measurement's own coordinated segment, or
    from a preceding subject segment in the same sentence when the
    measurement segment names none ("Chlorine measured; 1.2 ppm was
    normal"). Borrowing stops at a segment carrying its own quantity
    or result, so one reading never lends its analyte to another.
    """
    found = []
    for match in _MEASUREMENT.finditer(text):
        start, end = _clause_bounds(text, match)
        for boundary in _COORDINATION.finditer(text, start, end):
            if boundary.end() <= match.start():
                start = boundary.end()
            elif boundary.start() >= match.end():
                end = boundary.start()
                break
        segment = text[start:end]
        subjects = _measurement_subjects(segment)
        if not subjects:
            ctx_start = 0
            for boundary in re.finditer(r"\n|\.(?=\s|$)",
                                        text[:match.start()]):
                ctx_start = boundary.end()
            for prior in reversed(re.split(
                    _CLAUSE_BOUNDARY.pattern + "|"
                    + _COORDINATION.pattern, text[ctx_start:start],
                    flags=re.I)):
                if not prior.strip():
                    continue
                if _NUMBER_TOKEN.search(prior) or _EXCEPTION.search(prior) \
                        or any(result.search(prior)
                               for result, _ in _RESULT_CLAIMS):
                    break
                subjects = _measurement_subjects(prior)
                if subjects:
                    break
        value = match.group(1).replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        value = value.lstrip("+").lstrip("0") or "0"
        if value.startswith("."):
            value = "0" + value
        unit = _MEASUREMENT_UNITS.get(
            (match.group(2) or "").casefold())
        prefix = segment[:match.start() - start]
        following = re.match(r"\s*([A-Za-z]+)", text[match.end():])
        bare_eligible = bool(
            unit is None
            and not re.fullmatch(r"(?:19|20)\d{2}", value)
            and not (following
                     and following.group(1).casefold() in _COUNT_NOUNS)
            and ({_stem(word) for word in _WORD.findall(prefix)}
                 & subjects
                 or re.search(
                     r"\b(?:at|measured|recorded|reported|was|is|of)"
                     r"\s*$|[:=]\s*$", prefix, re.I)))
        found.append((value, unit, frozenset(subjects), bare_eligible))
    return found


def verify_summary_measurements(text: str, evidence) -> None:
    """Reject a summary measurement no single cited reading reports."""
    cited = [measurement for passage in evidence
             for measurement in _measurements(passage)]
    cited_subjects = set().union(*(m[2] for m in cited)) if cited else set()
    for value, unit, subjects, bare_eligible in _measurements(text):
        relevant = subjects & cited_subjects
        if unit is not None:
            candidates = [m for m in cited
                          if m[0] == value and m[1] == unit]
            if not candidates or (relevant and not any(
                    not m[2] or relevant & m[2] for m in candidates)):
                raise ValueError(
                    "Suggested summary measurement was not reported by "
                    "its cited reading.")
        elif bare_eligible and relevant and not any(
                m[0] == value and (not m[2] or relevant & m[2])
                for m in cited):
            raise ValueError(
                "Suggested summary measurement was not reported by "
                "its cited reading.")


# The non-verbatim exception exists for routine-readings summaries, not
# arbitrary Activity prose that happens to carry evidence: fabricated
# equipment attribution ("The boiler was inspected and found clean" on
# cooling-tower evidence) must stay rejected (#1819). A summary therefore
# needs readings shape on both sides -- cited evidence carrying a result
# or a measured quantity, and a summary stating a result -- and every
# subject word it uses must come from its evidence. Generic summary
# framing and result vocabulary are exempt; equipment and analyte names
# are not.
_SUMMARY_FRAMING = frozenset("""
    about above acceptable abnormal across after again against all also
    and are back been below between both but compliant conditions danger
    dangerously during each either every except exception exceptions
    failed found from further generally however in including into its
    level levels limit limits measured measurement measurements meet
    meets monthly more most no normal not now of off on only or other out
    overall parameter parameters passed per quality range readings
    reading requirements result results routine sample samples
    satisfactory service specification spec status still system systems
    taken test tests than that the their then there these this those
    tolerance treatment under unsatisfactory unacceptable until upon
    value values visit was water were what when where which while who
    whom whose why will with within without
    """.split())
_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
_QUANTITY = re.compile(
    r"\d[\d,]*(?:\.\d+)?\s*(?:ppm|ppb|mg/l|g/l|us/cm|µs/cm|ms/cm|"
    r"ntu|ph|°[cf]|psi|kpa|bar|gpm|l/min|cfm|amps?|volts?|kw|hz|rpm|"
    r"%|inches|in\.|ft|mm|cm)\b", re.I)


def _stem(word: str) -> str:
    word = word.casefold().strip("'-")
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[:-len(suffix)]
    return word


def verify_readings_summary_shape(text: str, evidence) -> None:
    """Reject non-verbatim text that is not a grounded readings summary."""
    joined = "\n".join(evidence)
    if not (_result_claims(joined) or _QUANTITY.search(joined)):
        raise ValueError(
            "Suggested summary evidence cited no readings.")
    if not _result_claims(text):
        raise ValueError(
            "Suggested summary stated no reading result.")
    evidence_words = {_stem(word) for word in _WORD.findall(joined)}
    ungrounded = {word for word in _WORD.findall(text)
                  if len(word) >= 3
                  and word.casefold() not in _SUMMARY_FRAMING
                  and _stem(word) not in evidence_words}
    if ungrounded:
        raise ValueError(
            "Suggested summary named subjects absent from its cited "
            "evidence.")


def anchored_fact_problem(fact, source, *, allow_legacy: bool = True) -> str:
    """Return a concrete reason, not approval. Never mutate existing facts."""
    if source is None or source.id != fact.source_id:
        return "A cited fact has the wrong source identity."
    if type(fact.page) is not int or not 1 <= fact.page <= len(source.page_texts):
        return "A cited fact has no valid source page."
    if fact.source_sha256 and fact.source_sha256 != source.sha256:
        return "A cited fact's original source SHA-256 changed."
    native = source.page_texts[fact.page - 1]
    if fact.page_sha256 and fact.page_sha256 != page_digest(native):
        return "A cited fact's source page text changed since it was read."
    if not fact.quote.strip():
        return "A cited fact has no source quotation."
    if fact.source_sha256 or fact.page_sha256:
        if fact.quote not in native:
            return "A cited fact's exact source page quotation changed."
    elif allow_legacy:
        # Legacy human/Copilot facts have no immutable anchor. The caller's
        # historical quote check remains in force; never silently add anchors.
        value = " ".join(native.split()).casefold()
        quote = " ".join(fact.quote.split()).casefold()
        if quote not in value:
            return "A legacy cited fact's source quotation changed."
    return ""
