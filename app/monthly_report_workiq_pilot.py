"""Default-off Work IQ review boundary, synthetic only (Refs #1362).

No HTTP, token acquisition, shared cache, draft writes or persistent storage.
A real Azure caller must first establish server-side identity, exact resource
entitlements, delegated consent, billing, source restrictions and retention.
Setting configuration alone must never make a live request possible.
"""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timezone
from uuid import uuid4

ASK_SCOPE = "api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask"
MANUAL_FALLBACK = "Copy Copilot prompt and review the pasted evidence manually."
SOURCE_KINDS = frozenset({"calendar", "mail", "document"})


@dataclass(frozen=True, repr=False)
class Scope:
    report: str
    revision: str
    contract: str
    month: date
    sites: frozenset[str]
    facilities: frozenset[str]

    def valid(self):
        return bool(self.report and self.revision and self.contract and self.month.day == 1
                    and self.sites and self.sites <= self.facilities and all(self.facilities))


@dataclass(frozen=True, repr=False)
class Policy:
    host: str = ""
    mode: str = "off"
    tenant: str = ""
    audience: str = ""
    users: frozenset[str] = frozenset()
    max_attempts: int = 0  # Synthetic session counter; NOT a credit cap.
    timeout_seconds: float = 10.0


@dataclass(frozen=True, repr=False)
class Grant:
    # Synthetic representation of a *verified server* grant, never browser input.
    tenant: str
    audience: str
    user: str
    scope: Scope
    consent: bool
    permission: str
    expires_at: datetime
    sources: frozenset[str]
    labels: frozenset[str]


@dataclass(frozen=True, repr=False)
class Fact:
    contract: str
    site: str
    service_date: date
    category: str  # monthly or standing_thermal
    key: str       # Synthetic evidence subject, used to flag disagreements.
    text: str
    source_kind: str
    source_id: str
    citation: str
    label: str
    readers: frozenset[str]


@dataclass(frozen=True, repr=False)
class Candidate:
    fact: Fact
    disagreement: bool


@dataclass(frozen=True, repr=False)
class Review:
    ticket: str
    candidates: tuple[Candidate, ...]


class ProviderFailure(Exception):
    """Synthetic failure class: do not expose arbitrary exception details."""


class SyntheticProvider:
    """In-memory invented fixtures only; deliberately incapable of networking."""

    def __init__(self, facts=(), failures=(), delay=0):
        self.facts = tuple(facts)
        self.failures = list(failures)
        self.delay = delay
        self.calls = 0

    async def ask(self, body):
        self.calls += 1
        if body["contextualResources"]["webContext"]["isWebEnabled"] is not False:
            raise ProviderFailure("denied")
        await asyncio.sleep(self.delay)
        if self.failures:
            raise ProviderFailure(self.failures.pop(0))
        return self.facts


def request_body(scope):
    """Documented per-turn REST envelope; never transmitted by this module."""
    return {
        "message": {"text": (
            f"Contract {scope.contract}; report month {scope.month:%Y-%m}. "
            f"Monthly evidence for {', '.join(sorted(scope.sites))} only. "
            f"Separate latest standing thermal evidence as of month end for "
            f"{', '.join(sorted(scope.facilities))}. Cite source, site, date, "
            "status and label; distinguish scheduled from completed and conflicts. "
            "Do not include prices or take actions."
        )},
        "locationHint": {"timeZone": "America/New_York"},
        "contextualResources": {"webContext": {"isWebEnabled": False}},
    }


def _eligible(fact, grant):
    scope = grant.scope
    if (fact.contract != scope.contract or grant.user not in fact.readers
            or fact.source_kind not in SOURCE_KINDS or fact.source_id not in grant.sources
            or not fact.label or fact.label not in grant.labels or not fact.key
            or not fact.text or not fact.citation.startswith("https://example.invalid/")):
        return False
    if fact.category == "monthly":
        return (fact.site in scope.sites and
                fact.service_date.replace(day=1) == scope.month)
    return (fact.category == "standing_thermal" and fact.site in scope.facilities
            and fact.service_date.replace(day=1) <= scope.month)


def _candidates(facts, grant):
    eligible = tuple(dict.fromkeys(f for f in facts if _eligible(f, grant)))
    groups = {}
    for fact in eligible:
        key = (fact.category, fact.site, fact.service_date, fact.key)
        groups.setdefault(key, set()).add(fact.text)
    return tuple(Candidate(f, len(groups[(f.category, f.site, f.service_date, f.key)]) > 1)
                 for f in sorted(eligible, key=lambda f: (f.category, f.site, f.service_date, f.key)))


class PilotSession:
    """One disposable session. No lookup at construction/bind, no automatic apply.

    get_grant must be a server-side fresh authorization lookup. This class
    checks its synthetic representation, NOT signatures or real Entra tokens.
    Call bind on identity/scope changes, and cancel on logout or abandonment.
    """

    def __init__(self, policy, get_grant, provider):
        self.policy = policy
        self._get_grant = get_grant
        self._provider = provider
        self._binding = None
        self._epoch = 0
        self._pending = None
        self._pending_grant = None
        self._task = None
        self.attempts = 0

    def bind(self, user, scope):
        binding = (user, scope)
        if binding != self._binding:
            self.cancel()
            self._binding = binding

    def cancel(self):
        self._epoch += 1
        self._pending = self._pending_grant = None
        if self._task is not None:
            self._task.cancel()

    def _grant(self):
        p = self.policy
        if (p.host != "azure-dev" or p.mode != "synthetic"
                or type(self._provider) is not SyntheticProvider or not self._binding
                or not p.tenant or not p.audience or not 0 < p.max_attempts <= 20
                or not 0 < p.timeout_seconds <= 30):
            return None
        user, scope = self._binding
        try:
            grant = self._get_grant()
            if (user and user in p.users and scope.valid() and grant.user == user
                    and grant.scope == scope and grant.tenant == p.tenant
                    and grant.audience == p.audience and grant.consent is True
                    and grant.permission == ASK_SCOPE and grant.sources and grant.labels
                    and grant.expires_at > datetime.now(timezone.utc)):
                return grant
        except Exception:
            pass  # Fail closed, with no exception details in logs or UI.
        return None

    async def lookup(self, *, requested=False):
        """Return only a bounded outcome code; candidates require a fresh view."""
        if not requested:
            return "idle"
        if self.policy.mode == "off" or self.policy.host != "azure-dev":
            return "off"
        if self.policy.mode != "synthetic":
            return "unavailable"  # No live transport, even with a live flag.
        if self._task is not None:
            return "busy"
        self._pending = self._pending_grant = None
        grant = self._grant()
        if grant is None:
            return "denied"
        epoch = self._epoch
        self._task = asyncio.current_task()
        try:
            # At most one retry for an explicitly unsubmitted synthetic request.
            # No retry on timeout, denial, quota, unknown failure, or cancellation.
            async with asyncio.timeout(self.policy.timeout_seconds):
                for attempt in range(2):
                    if self._epoch != epoch or self._grant() != grant:
                        return "denied"
                    if self.attempts >= self.policy.max_attempts:
                        return "quota"
                    self.attempts += 1
                    try:
                        facts = await self._provider.ask(request_body(grant.scope))
                        break
                    except ProviderFailure as exc:
                        code = exc.args[0] if exc.args else "unavailable"
                        if code == "not_submitted" and attempt == 0:
                            continue
                        return code if code in ("quota", "denied") else "unavailable"
            if self._epoch != epoch or self._grant() != grant:
                return "denied"
            candidates = _candidates(facts, grant)
            self._pending = Review(uuid4().hex, candidates)
            self._pending_grant = grant
            return "review" if candidates else "no_evidence"
        except TimeoutError:
            return "timeout"
        except asyncio.CancelledError:
            return "cancelled"
        except Exception:
            return "unavailable"
        finally:
            self._task = None

    def view(self):
        if self._pending is None or self._grant() != self._pending_grant:
            self._pending = self._pending_grant = None
            return None
        return self._pending

    def review(self, ticket, indices, *, confirmed=False):
        """One-shot, explicit handoff of selected facts; never touches a draft.

        Conflicting candidates require independent source resolution outside this
        helper. Preserve citation, label and ACL metadata in the returned facts.
        """
        pending = self.view()
        if not confirmed or pending is None or pending.ticket != ticket:
            return ()
        indices = tuple(indices)
        if (not indices or any(type(i) is not int or not 0 <= i < len(pending.candidates)
                               for i in indices)
                or any(pending.candidates[i].disagreement for i in indices)):
            return ()
        facts = tuple(pending.candidates[i].fact for i in dict.fromkeys(indices))
        self._pending = self._pending_grant = None
        return facts
