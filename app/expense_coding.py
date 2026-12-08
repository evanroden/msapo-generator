"""Expense-only, server-configured job catalogs. No workbook is loaded by the app."""

from dataclasses import dataclass
from functools import lru_cache
import json
import os
import re

from app.job_numbers import JOB_NUMBER_OPTIONS, job_number_identifier, job_numbers_for_contract

CATALOG_ENV = "EPC_EXPENSE_CODING_JSON"
JOB_ID = re.compile(r"(?:[0-9]{7,12}|[A-Z]{2}[0-9]{6,10}|[0-9]{7,10}[A-Z])")
COMPONENT = re.compile(r"[A-Z0-9]{1,16}")
HOME_BU = re.compile(r"[A-Za-z0-9]{1,12}")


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
            if not isinstance(entries, list) or not 1 <= len(entries) <= 200:
                raise ValueError
            seen = set()
            jobs = []
            for entry in entries:
                if (not isinstance(entry, dict) or not {"id", "label"} <= set(entry)
                        or set(entry) - {"id", "label", "travel_type", "travel_code"}):
                    raise ValueError
                identifier = _label(entry["id"])
                if not JOB_ID.fullmatch(identifier) or identifier in seen:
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
    if division or any(s.account == account for s in scopes):
        return ()
    matches = job_numbers_for_contract(account)
    # The PO form deliberately falls back to the entire dropdown. That is
    # never evidence for the account being charged on an expense report.
    return () if matches == JOB_NUMBER_OPTIONS else matches


def expense_job_identifier(value):
    if isinstance(value, str) and JOB_ID.fullmatch(value):
        return value
    return job_number_identifier(value) if value in JOB_NUMBER_OPTIONS else None
