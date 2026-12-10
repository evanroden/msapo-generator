"""Expense-only, server-configured job catalogs. No workbook is loaded by the app."""

from dataclasses import dataclass
from functools import lru_cache
import json
import os
import re

from app.job_numbers import JOB_NUMBER_OPTIONS, _account_label, job_number_identifier

CATALOG_ENV = "EPC_EXPENSE_CODING_JSON"
# Explicitly configured identifiers are text, not PO display labels. Permit
# internal punctuation without changing spelling, zero padding or case.
# Never accept whitespace, formula prefixes, or ambiguous separators.
JOB_ID = re.compile(r"(?=[A-Za-z0-9._/-]{1,32}\Z)(?=[A-Za-z0-9._/-]*[0-9])[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
COMPONENT = re.compile(r"(?=[A-Za-z0-9._/-]{1,16}\Z)[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
HOME_BU = re.compile(r"(?=[A-Za-z0-9._/-]{1,12}\Z)[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")

# Preserve only the repository's explicit legacy aliases. A new or expanded
# accounting context needs a reviewed catalog, not a name-similarity guess.
_LEGACY_LABELS = {
    "Rochester Regional Health": "RRH",
    "Unity Health System": "Unity",
    "Unity Health": "Unity",
    "Memorial Health Illinois": "MEM HEALTH IL",
}


@dataclass(frozen=True)
class ExpenseJob:
    identifier: str
    label: str
    travel_type: str = ""
    travel_code: str = ""


@dataclass(frozen=True)
class ExpenseScope:
    account: str
    division: str
    jobs: tuple[ExpenseJob, ...]


def _label(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 120
            or any(not c.isprintable() for c in value)):
        raise ValueError
    return value.strip()


@lru_cache(maxsize=2)
def _parse(raw):
    if not raw.strip():
        return (), False
    try:
        if len(raw) > 262144:
            raise ValueError
        records = json.loads(raw)
        if not isinstance(records, list) or not 1 <= len(records) <= 300:
            raise ValueError
        scopes = []
        identities = set()
        for record in records:
            if not isinstance(record, dict) or set(record) != {"account", "division", "jobs"}:
                raise ValueError
            account = _label(record["account"])
            division = _label(record["division"])
            key = (account.casefold(), division.casefold())
            if key in identities:
                raise ValueError
            identities.add(key)
            entries = record["jobs"]
            # An empty approved scope is an explicit deny, e.g. after its
            # last job is deactivated. It must not disable unrelated scopes.
            if not isinstance(entries, list) or len(entries) > 200:
                raise ValueError
            seen = set()
            jobs = []
            for entry in entries:
                if (not isinstance(entry, dict) or not {"id", "label"} <= set(entry)
                        or set(entry) - {"id", "label", "travel_type", "travel_code"}):
                    raise ValueError
                identifier = _label(entry["id"])
                if (identifier != entry["id"] or not JOB_ID.fullmatch(identifier) or identifier in seen
                        or identifier in JOB_NUMBER_OPTIONS):
                    # A configured ID cannot be a legacy display option: the
                    # export would otherwise have two interpretations.
                    raise ValueError
                seen.add(identifier)
                kind, code = entry.get("travel_type", ""), entry.get("travel_code", "")
                if (not isinstance(kind, str) or not isinstance(code, str)
                        or bool(kind) != bool(code)
                        or (kind and not (COMPONENT.fullmatch(kind) and COMPONENT.fullmatch(code)))):
                    raise ValueError
                jobs.append(ExpenseJob(identifier, _label(entry["label"]), kind, code))
            scopes.append(ExpenseScope(account, division, tuple(jobs)))
        return tuple(scopes), False
    except (ValueError, RecursionError):
        # Report setup trouble without exposing private codes or configuration.
        return (), True


def catalog():
    return _parse(os.environ.get(CATALOG_ENV, ""))


def scope_for(account, division):
    scopes, _ = catalog()
    return next((s for s in scopes if s.account == account and s.division == division), None)


def divisions_for(account):
    scopes, _ = catalog()
    return tuple(s.division for s in scopes if s.account == account)


def expense_jobs(account, division=""):
    scopes, malformed = catalog()
    if malformed:
        return ()
    scoped = scope_for(account, division)
    if scoped:
        return tuple(job.identifier for job in scoped.jobs)
    if not isinstance(account, str) or division or any(s.account.casefold() == account.casefold() for s in scopes):
        return ()
    # An exact legacy label or explicit legacy alias is the only fallback.
    # PO's prefix / first-word matcher is deliberately NOT used by Expense.
    label = _LEGACY_LABELS.get(account, account)
    return tuple(option for option in JOB_NUMBER_OPTIONS
                 if _account_label(option).casefold() == label.casefold()) if label else ()


def expense_job_identifier(value):
    if not isinstance(value, str):
        return None
    if value in JOB_NUMBER_OPTIONS:
        return job_number_identifier(value)
    return value if JOB_ID.fullmatch(value) else None
