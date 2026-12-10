"""
Configuration module for Purchase Order Process Control.
Loads settings from environment variables and .env file.
"""

import os
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# ── Paths ──────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = BASE_DIR / "templates" / "Master_MSAPO_Template.docx"
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

# ── Anthropic ──────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
# When a new Sonnet version is released, update this default or set the
# ANTHROPIC_MODEL environment variable (e.g. in .env or Render dashboard).
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

# Fallback zone when Streamlit cannot report the operator's browser zone.
#
# Nothing sets TZ in the Dockerfile, render.yaml or docker-compose.yml, so the
# container runs UTC -- which is 4-5 hours ahead of every US contract this tool
# serves. date.today() therefore rolled over at 8pm Eastern, and an employee
# filing in the evening got TOMORROW'S DATE defaulted onto the expense form the
# approver signs. Mileage travel dates inherit it through the track-the-default
# protocol, so one wrong default propagated down the whole report.
#
# America/New_York remains the auditable fallback for test runs, older clients,
# and request contexts without browser metadata. The production page passes
# ``st.context.timezone`` into ``operator_today`` so one shared deployment can
# serve Eastern, Central, Mountain, and Pacific operators without giving all of
# them the same rollover boundary. The date remains visible and editable before
# generation; this function supplies a default, not an authorization decision.
EPC_TIMEZONE = os.getenv("EPC_TIMEZONE", "America/New_York").strip() or "America/New_York"


def operator_today(browser_timezone: str | None = None) -> "date":
    """Today's date in the browser zone, with a deployment-zone fallback.

    Use this instead of date.today() for any value an operator SEES or signs.
    date.today() reads the container clock, which is UTC in every deployment of
    this app.

    Streamlit supplies an IANA browser-zone name. Invalid or missing browser
    metadata falls back to ``EPC_TIMEZONE``; an invalid deployment setting then
    falls back to the container date rather than taking the workflow down.
    """
    candidates = (str(browser_timezone or "").strip(), EPC_TIMEZONE)
    for timezone_name in candidates:
        if not timezone_name:
            continue
        try:
            return datetime.now(ZoneInfo(timezone_name)).date()
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return date.today()


# ── Expense approval routing ──────────────────────────────────────────
# Every expense report goes TO the ENFRA director of the filer's contract, with
# the filer's own manager on Cc. The director is per contract and comes from
# here; the manager is per employee and is entered (then remembered) in the
# form. The contract ADMINISTRATOR is deliberately not the recipient -- that was
# the pre-2026-09-28 routing, and the RRH_APPROVER_NAME / RRH_APPROVER_EMAIL
# variables that held one are no longer read, so a stale value left in a
# deployment cannot quietly keep reports going to the administrator.
#
# Format: a JSON object keyed by the account name exactly as the expense
# account selector shows it (case and spacing are forgiven), e.g.
#   {"Rochester Regional Health": {"name": "...", "email": "..."}}
# Real names and addresses belong in the deployment environment only. This
# repository is public, and tests/test_public_repository_hygiene.py fails the
# build if an ENFRA address is committed anywhere in it.
#
# A configured director is ACCOUNT POLICY: expense_ui seeds it ahead of any
# director a device remembers, so a change here reaches everyone who has filed
# before, not only first-time filers.
EXPENSE_ACCOUNT_DIRECTORS_JSON = os.getenv("EXPENSE_ACCOUNT_DIRECTORS_JSON", "").strip()


def _account_match_key(account: str | None) -> str:
    return " ".join(str(account or "").split()).casefold()


def _parse_account_directors(raw: str) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Parse the director map into {account key: (name, email)} plus problems.

    Never raises: a malformed deployment value must not take the expense page
    down. Each problem is a sentence naming the variable, shown to the filer so
    a broken entry is visible instead of silently leaving the field blank.
    """
    if not raw:
        return {}, []
    import json

    try:
        data = json.loads(raw)
    except ValueError:
        return {}, ["EXPENSE_ACCOUNT_DIRECTORS_JSON is not valid JSON."]
    if not isinstance(data, dict):
        return {}, ["EXPENSE_ACCOUNT_DIRECTORS_JSON must be a JSON object keyed by account."]
    directors: dict[str, tuple[str, str]] = {}
    problems: list[str] = []
    for account, entry in data.items():
        name = email = ""
        if isinstance(entry, dict):
            name = " ".join(str(entry.get("name") or "").split())
            email = str(entry.get("email") or "").strip()
        if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            problems.append(
                f"EXPENSE_ACCOUNT_DIRECTORS_JSON entry for {account!r} needs a "
                "name and a valid email."
            )
            continue
        directors[_account_match_key(account)] = (name, email)
    return directors, problems


_ACCOUNT_DIRECTORS, _ACCOUNT_DIRECTOR_PROBLEMS = _parse_account_directors(
    EXPENSE_ACCOUNT_DIRECTORS_JSON
)


def account_director(account: str | None) -> tuple[str, str] | None:
    """The configured ENFRA director (name, email) for an account, or None."""
    return _ACCOUNT_DIRECTORS.get(_account_match_key(account))


def director_config_problems(known_accounts) -> list[str]:
    """Malformed entries plus keys that match no known account.

    An unmatched key is almost always a typo ("Rochester Regional") and would
    otherwise leave that account without a director and nothing on screen
    saying why.
    """
    known = {_account_match_key(account) for account in known_accounts}
    unmatched = sorted(key for key in _ACCOUNT_DIRECTORS if key not in known)
    return list(_ACCOUNT_DIRECTOR_PROBLEMS) + [
        f"EXPENSE_ACCOUNT_DIRECTORS_JSON names an account the tool does not "
        f"know: {key!r}."
        for key in unmatched
    ]


# ── PDF Conversion Backend ────────────────────────────────────────────
# Options: "libreoffice", "gotenberg", "docx2pdf"
PDF_BACKEND = os.getenv("PDF_BACKEND", "libreoffice")
GOTENBERG_URL = os.getenv("GOTENBERG_URL", "http://localhost:3000")

# ── Hardcoded Facilities (RRH Network) ────────────────────────────────
# Site list: one entry per physical campus; aliases cover street, ZIP and spelled-out forms.
FACILITIES = {
    "rochester_general": {
        "name": "Rochester General Hospital",
        "address": "1425 Portland Ave, Rochester, NY 14621",
        "aliases": ["rochester general", "rgh", "portland ave", "14621"],
    },
    "unity": {
        "name": "Unity Hospital",
        "address": "1555 Long Pond Rd, Rochester, NY 14626",
        "aliases": ["unity hospital", "long pond", "14626"],
    },
    "unity_specialty": {
        "name": "Unity Specialty Hospital",
        "address": "89 Genesee St, Rochester, NY 14611",
        "aliases": ["unity specialty"],
    },
    "st_marys": {
        "name": "St. Mary's Medical Campus",
        "address": "89 Genesee St, Rochester, NY 14611",
        "aliases": ["saint mary", "saint marys", "st. mary", "st mary", "st. mary's", "st marys", "89 genesee"],
    },
    "united_memorial": {
        "name": "United Memorial Medical Center",
        "address": "127 North St, Batavia, NY 14020",
        "aliases": ["united memorial", "ummc", "batavia", "14020", "127 north"],
    },
    "newark_wayne": {
        "name": "Newark-Wayne Community Hospital",
        "address": "1200 Driving Park Ave, Newark, NY 14513",
        "aliases": ["newark-wayne", "newark wayne", "driving park", "14513"],
    },
    "canton_potsdam": {
        "name": "Canton-Potsdam Hospital",
        "address": "50 Leroy St, Potsdam, NY 13676",
        "aliases": ["canton-potsdam", "canton potsdam", "potsdam", "leroy st", "13676"],
    },
    "gouverneur": {
        "name": "Gouverneur Hospital",
        "address": "77 W Barney St, Gouverneur, NY 13642",
        "aliases": ["gouverneur", "barney st", "13642"],
    },
    "massena": {
        "name": "Massena Hospital",
        "address": "1 Hospital Dr, Massena, NY 13662",
        "aliases": ["massena", "13662"],
    },
    "clifton_springs": {
        "name": "Clifton Springs Hospital & Clinic",
        "address": "2 Coulter Rd, Clifton Springs, NY 14432",
        "aliases": ["clifton springs", "coulter rd", "14432"],
    },
}

# ── Cost Code Mappings ─────────────────────────────────────────────
# Format: service year + site letter + work suffix  →  e.g. "02CEABA"
# The leading two digits are the RRH contract's service year: year 1 codes
# were 01-prefixed; the current year 2 makes them 02-prefixed (01GEAR ->
# 02GEAR). Roll this one constant when the service year advances.
COST_CODE_SERVICE_YEAR_PREFIX = "02"

SITE_COST_CODE_LETTERS: dict[str, str] = {
    "rochester_general": "B",
    "united_memorial": "C",
    "newark_wayne": "D",
    "clifton_springs": "E",
    "unity": "F",
    "st_marys": "G",
    "canton_potsdam": "H",
    "massena": "I",
    "gouverneur": "J",
}

# Appendix A has not supplied a cost-code letter for these configured sites.
# They remain selectable, but the operator must enter a code and generation is
# blocked while it is blank. Do not invent or infer a letter here.
MANUAL_COST_CODE_SITES: frozenset[str] = frozenset()


_STREET_WORDS = {
    "st": "street", "ave": "avenue", "rd": "road", "dr": "drive", "blvd": "boulevard",
    "w": "west", "e": "east", "n": "north", "s": "south",
}
_STREET_TAIL = {"st", "ave", "rd", "dr", "blvd"}


def _derived_aliases(fac: dict, with_address: bool) -> list[str]:
    """Aliases every site gets without hand-listing them.

    - the street address ("89 Genesee St") as written and spelled out
      ("89 Genesee Street"), and the ZIP (only when ``with_address``);
    - "saint" spellings of any name or alias that starts with "St."/"St".
    """
    found: list[str] = []
    street = (fac.get("address") or "").split(",")[0].strip().lower()
    if street and with_address:
        words = street.replace(".", "").split()
        found.append(" ".join(words))
        found.append(" ".join(
            _STREET_WORDS.get(w, w) if i and (w in _STREET_TAIL or (i == 1 and words[0].isdigit()))
            else w for i, w in enumerate(words)))
        zip_match = re.search(r"\b(\d{5})\s*$", fac.get("address") or "")
        if zip_match:
            found.append(zip_match[1])
    for term in (fac["name"].split("(")[0].strip(), *fac.get("aliases", [])):
        match = re.match(r"\s*st\.?\s+(.*)$", term, re.I)
        if match:
            found.append("saint " + match[1].lower())
            found.append("st. " + match[1].lower())
    return found


def _add_derived_aliases() -> None:
    """Two entries may share one address. Only the first one that has a cost-code
    letter (else the first listed) owns the address and ZIP aliases, so a street
    match never depends on dict order."""
    owner_of: dict[str, str] = {}
    for key, fac in FACILITIES.items():
        address = fac.get("address", "")
        best = owner_of.get(address)
        if best is None or (best not in SITE_COST_CODE_LETTERS and key in SITE_COST_CODE_LETTERS):
            owner_of[address] = key
    for key, fac in FACILITIES.items():
        merged = list(fac.get("aliases", []))
        for alias in _derived_aliases(fac, owner_of.get(fac.get("address", "")) == key):
            if alias and alias.lower() not in {x.lower() for x in merged}:
                merged.append(alias)
        fac["aliases"] = merged


_add_derived_aliases()

WORK_CATEGORY_SUFFIXES: dict[str, str] = {
    "chemical_treatment": "CHEM",
    "building_automation": "EABA",
    "electrical_pm": "EAEPM",
    "preventive_maintenance": "EAPM",
    "repairs": "EAR",
    "repair_cap": "EARC",       # Newark Wayne only
    "steam_trap": "STSRC",
    "water_softener": "WS",
}

WORK_CATEGORY_DISPLAY: dict[str, str] = {
    "chemical_treatment": "Chemical Treatment",
    "building_automation": "Building Automation",
    "electrical_pm": "Electrical PM",
    "preventive_maintenance": "Preventive Maintenance",
    "repairs": "Repairs",
    "repair_cap": "Repair Cap",
    "steam_trap": "Steam Trap Survey & Repair",
    "water_softener": "Water Softener",
}

FACILITY_SHORT_NAMES: dict[str, str] = {
    "rochester_general": "RGH",
    "united_memorial": "UMMC",
    "newark_wayne": "Newark Wayne",
    "clifton_springs": "Clifton Springs",
    "unity": "Unity",
    "unity_specialty": "Unity Specialty",
    "st_marys": "St. Mary's",
    "canton_potsdam": "Canton Potsdam",
    "massena": "Massena",
    "gouverneur": "Gouverneur",
}

# Submission side only. Unity Specialty Hospital and St. Mary's Medical Campus
# are one site (same address, one cost-code letter). The monthly report keeps
# them as two catalog entries, so FACILITIES and FACILITY_SHORT_NAMES still list
# both; the quote/PO flow resolves the retired key and label to st_marys.
LEGACY_FACILITY_KEYS: dict[str, str] = {"unity_specialty": "st_marys"}
LEGACY_SITE_LABELS: dict[str, str] = {"Unity Specialty": "St. Mary's"}
SUBMISSION_SITE_LABELS: dict[str, str] = {
    key: label for key, label in FACILITY_SHORT_NAMES.items() if key not in LEGACY_FACILITY_KEYS}


def canonical_facility_key(key: str | None) -> str | None:
    """Map a retired submission facility key to the current one."""
    return LEGACY_FACILITY_KEYS.get(key, key) if key else key


def canonical_site_label(label: str | None) -> str | None:
    """Map a retired submission site label (saved draft) to the current one."""
    return LEGACY_SITE_LABELS.get(label, label) if label else label


# Which work categories actually have a cost-code line at each site (Appendix A).
# Water softener exists only where budgeted; repair_cap only at Newark Wayne;
# Massena & Gouverneur carry steam-trap work only.
_FULL = [
    "chemical_treatment", "building_automation", "electrical_pm",
    "preventive_maintenance", "repairs", "steam_trap", "water_softener",
]
_NO_SOFTENER = [c for c in _FULL if c != "water_softener"]
SITE_VALID_CATEGORIES: dict[str, list[str]] = {
    "rochester_general": _FULL,
    "united_memorial": _FULL,
    "unity": _FULL,
    # The facility is real and selectable, but no automatic cost-code letter is
    # configured. The UI therefore requires a manual cost code for this site.
    "unity_specialty": _NO_SOFTENER,
    "st_marys": _FULL,
    "newark_wayne": [
        "chemical_treatment", "building_automation", "electrical_pm",
        "preventive_maintenance", "repairs", "repair_cap", "steam_trap",
    ],
    "clifton_springs": _NO_SOFTENER,
    "canton_potsdam": _NO_SOFTENER,
    "massena": ["steam_trap"],
    "gouverneur": ["steam_trap"],
}


def alias_matches(alias: str, haystack: str) -> bool:
    """Whether ``alias`` occurs in ``haystack`` as WHOLE WORDS.

    A bare substring test is not safe here, and the failure is not hypothetical:
    the alias "unity hospital" is a substring of "Community Hospital", so
    Newark-Wayne Community Hospital matched Unity Hospital and was silently
    rewritten to Unity's name and address -- which then produced Unity's
    cost-code letter (01F... instead of 01D...) and dropped repair_cap, a
    category that exists ONLY at Newark-Wayne.

    Lookarounds rather than ``\\b`` because several aliases carry punctuation
    ("st. mary", "canton-potsdam", "127 north"); ``\\b`` after a "." asserts the
    wrong thing, while ``(?!\\w)`` means "not followed by another word character"
    for every alias shape.
    """
    if not alias or not haystack:
        return False
    return re.search(
        rf"(?<!\w){re.escape(alias.lower())}(?!\w)", haystack.lower()
    ) is not None


def facility_key_from_name(display_name: str) -> str | None:
    """Reverse-lookup: given a display name like 'United Memorial Medical Center',
    return the config key like 'united_memorial'. Returns None if no match.

    Two passes, and the order matters. The exact-name pass must run over ALL
    facilities before any alias is tried, because two sites share a name stem
    ("Unity Hospital" / "Unity Specialty Hospital") and dict order would
    otherwise decide which one wins.
    """
    if not display_name:
        return None
    lower = display_name.lower()
    # Pass 1: exact full-name match (avoids substring false positives)
    for key, fac in FACILITIES.items():
        if fac["name"].lower() == lower:
            return canonical_facility_key(key)
    # Pass 2: whole-word alias match. NOT a substring test -- see alias_matches.
    for key, fac in FACILITIES.items():
        if any(alias_matches(a, lower) for a in fac.get("aliases", [])):
            return canonical_facility_key(key)
    return None


def lookup_cost_code(facility_key: str | None, work_category: str | None) -> str | None:
    """Build a code such as '02CEABA' from facility + work category.
    Returns None if either piece is missing, invalid, or deliberately unmapped."""
    if not facility_key or not work_category:
        return None
    letter = SITE_COST_CODE_LETTERS.get(facility_key)
    suffix = WORK_CATEGORY_SUFFIXES.get(work_category)
    if not letter or not suffix:
        return None
    # Only build a code for categories that actually exist at this site
    if work_category not in SITE_VALID_CATEGORIES.get(facility_key, []):
        return None
    return f"{COST_CODE_SERVICE_YEAR_PREFIX}{letter}{suffix}"


def valid_categories_for_site(facility_key: str | None) -> list[str]:
    """Return the work-category keys valid for a facility (Appendix A)."""
    if not facility_key:
        return list(WORK_CATEGORY_SUFFIXES.keys())
    return SITE_VALID_CATEGORIES.get(facility_key, _NO_SOFTENER)
