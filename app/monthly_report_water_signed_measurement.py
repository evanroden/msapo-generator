"""Recognize exact signed lab readings as review candidates, not approved pages."""
import re
from decimal import Decimal

_SIGNOFF = re.compile(
    r"^[ \t]*(?:signature|signed by|authorized by|accepted by|approved by)(?:[ \t]*:|[ \t]+|$)",
    re.I,
)
WATER_MEASUREMENT_LABEL = (
    r"(?:pH|(?:specific )?conductivity|colony count|heterotrophic plate count|HPC|total bacteria|"
    r"dip[ -]slides?|chlorides?|(?:free|total) chlorine|ORP|"
    r"oxidation[ -]reduction potential|legionella(?:[ \t]+(?:pneumophila|spp\.?))?(?:[ \t]+result)?)"
)
_COUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,9})"
_NUMBER = _COUNT + r"(?:\.[0-9]{1,4})?"
_PH = re.compile(r"pH[ \t]*(?::|=|[ \t])[ \t]*([0-9]{1,2}(?:\.[0-9]{1,3})?)", re.I)
# A physical unit is mandatory. Match the complete line so a telephone,
# equipment identifier or an annotation after a number cannot qualify.
_CONDUCTIVITY = re.compile(
    r"(?i:(?:specific )?conductivity)[ \t]*(?::|=|[ \t])[ \t]*"
    r"[0-9]{1,9}(?:\.[0-9]{1,4})?[ \t]*(?:[uµμm]S/cm)",
)
_CFU = re.compile(
    r"(?i:colony count|heterotrophic plate count|HPC|total bacteria|dip[ -]slides?)[ \t]*(?::|=|[ \t])[ \t]*"
    r"[<>]?[ \t]*" + _COUNT + r"[ \t]*(?i:CFU)(?:[ \t]*/[ \t]*(?:mL|100[ \t]*mL))?",
)
_CONCENTRATION = re.compile(
    r"(?i:chlorides?|(?:free|total) chlorine)[ \t]*(?::|=|[ \t])[ \t]*"
    r"[<>]?[ \t]*" + _NUMBER + r"[ \t]*(?i:mg/L|ppm)",
)
_POTENTIAL = re.compile(
    r"(?i:ORP|oxidation[ -]reduction potential)[ \t]*(?::|=|[ \t])[ \t]*"
    r"[+-]?" + _NUMBER + r"[ \t]*(?i:mV)",
)
_LEGIONELLA = re.compile(
    r"(?i:legionella(?:[ \t]+(?:pneumophila|spp\.?))?(?:[ \t]+result)?)[ \t]*[:=][ \t]*"
    r"(?i:not detected|detected)",
)
_WRAPPED_LABEL = re.compile(
    WATER_MEASUREMENT_LABEL + r"[ \t]*:?", re.I,
)


def signed_water_measurement(text: str) -> bool:
    """Match an explicit result near a sign-off; no source or render permission."""
    lines = text.splitlines()
    if not any(_SIGNOFF.match(line) for line in lines):
        return False
    for index, raw in enumerate(lines):
        line = raw.strip(" \t")
        if (_WRAPPED_LABEL.fullmatch(line) and index + 1 < len(lines)
                and lines[index + 1].strip(" \t")):
            # Only an unambiguous label and its immediately following line,
            # never arbitrary nearby rows or unqualified numeric text.
            line = line.rstrip(": \t") + ": " + lines[index + 1].strip(" \t")
        ph = _PH.fullmatch(line)
        if ph and Decimal(ph[1]) <= Decimal(14):
            return True
        if any(pattern.fullmatch(line) for pattern in
               (_CONDUCTIVITY, _CFU, _CONCENTRATION, _POTENTIAL, _LEGIONELLA)):
            return True
    return False
