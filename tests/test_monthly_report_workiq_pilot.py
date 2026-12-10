import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from app.monthly_report_workiq_pilot import (
    ASK_SCOPE, MANUAL_FALLBACK, Fact, Grant, PilotSession, Policy, Scope,
    SyntheticProvider, request_body,
)


SCOPE = Scope("report", "rev", "contract", date(2026, 11, 1),
              frozenset({"A"}), frozenset({"A", "B"}))
POLICY = Policy("azure-dev", "synthetic", "tenant", "app", frozenset({"u1", "u2"}), 3)
GRANT = Grant("tenant", "app", "u1", SCOPE, True, ASK_SCOPE,
              datetime.now(timezone.utc) + timedelta(hours=1),
              frozenset({"mail", "calendar", "doc"}), frozenset({"internal"}))
MAIL = Fact("contract", "A", date(2026, 11, 3), "monthly", "pump", "Pump repaired",
            "mail", "mail", "https://example.invalid/mail", "internal", frozenset({"u1"}))
CAL = replace(MAIL, key="meeting", text="Meeting scheduled", source_kind="calendar",
              source_id="calendar", citation="https://example.invalid/cal",
              readers=frozenset({"u1", "u2"}))
DOC = replace(MAIL, site="B", service_date=date(2026, 10, 1), category="standing_thermal",
              key="capacity", text="Capacity 5 kW", source_kind="document", source_id="doc",
              citation="https://example.invalid/doc")


def session(policy=POLICY, grant=GRANT, provider=None):
    current = [grant]
    provider = provider if provider is not None else SyntheticProvider((MAIL, CAL, DOC))
    pilot = PilotSession(policy, lambda: current[0], provider)
    pilot.bind(grant.user, grant.scope)
    return pilot, provider, current


def lookup(pilot, requested=True):
    return asyncio.run(pilot.lookup(requested=requested))


@pytest.mark.parametrize("host", ["render", "azure-dev", "azure-prod", ""])
def test_default_off_and_no_page_open_call(host):
    pilot, provider, _ = session(Policy(host=host))
    assert lookup(pilot, False) == "idle"
    assert lookup(pilot) == "off"
    assert pilot.view() is None and provider.calls == 0
    assert MANUAL_FALLBACK.startswith("Copy Copilot prompt")


@pytest.mark.parametrize("policy, status", [
    (replace(POLICY, host="render"), "off"),
    (replace(POLICY, host="azure-prod"), "off"),
    (replace(POLICY, mode="live"), "unavailable"),
    (replace(POLICY, max_attempts=0), "denied"),
    (replace(POLICY, users=frozenset()), "denied"),
])
def test_host_mode_and_named_user_gate(policy, status):
    pilot, provider, _ = session(policy)
    assert lookup(pilot) == status and provider.calls == 0


@pytest.mark.parametrize("grant", [
    replace(GRANT, tenant="other"), replace(GRANT, audience="other"),
    replace(GRANT, consent=False), replace(GRANT, permission="Mail.Read"),
    replace(GRANT, user="outsider"), replace(GRANT, sources=frozenset()),
    replace(GRANT, labels=frozenset()),
    replace(GRANT, expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc)),
])
def test_denial(grant):
    pilot, provider, _ = session(grant=grant)
    assert lookup(pilot) == "denied" and provider.calls == 0


def test_month_sites_acl_labels_and_manual_review():
    bad = (replace(MAIL, site="B"), replace(MAIL, contract="other"),
           replace(MAIL, service_date=date(2026, 10, 1)), replace(MAIL, label="restricted"),
           replace(MAIL, source_id="unknown"), replace(MAIL, readers=frozenset({"u2"})),
           replace(MAIL, citation="https://external.invalid/a"),
           replace(DOC, service_date=date(2026, 12, 1)))
    pilot, provider, _ = session(provider=SyntheticProvider((MAIL, CAL, DOC, MAIL, *bad)))
    draft = {"manual": "keep"}
    assert lookup(pilot, False) == "idle" and provider.calls == 0
    assert lookup(pilot) == "review" and provider.calls == 1
    pending = pilot.view()
    assert {c.fact for c in pending.candidates} == {MAIL, CAL, DOC}
    assert draft == {"manual": "keep"}
    assert pilot.review(pending.ticket, [0]) == ()
    assert pilot.review("old", [0], confirmed=True) == ()
    assert pilot.review(pending.ticket, [-1], confirmed=True) == ()
    chosen = pilot.review(pending.ticket, range(3), confirmed=True)
    assert set(chosen) == {MAIL, CAL, DOC} and draft == {"manual": "keep"}
    assert pilot.review(pending.ticket, [0], confirmed=True) == ()
    body = request_body(SCOPE)
    assert body["contextualResources"]["webContext"]["isWebEnabled"] is False
    assert "Monthly evidence for A only" in body["message"]["text"]
    assert "A, B" in body["message"]["text"]


def test_two_users_no_cache_and_revocation():
    provider = SyntheticProvider((MAIL, CAL, DOC))
    first, _, current = session(provider=provider)
    second, _, _ = session(grant=replace(GRANT, user="u2"), provider=provider)
    assert lookup(first) == lookup(second) == "review" and provider.calls == 2
    assert [c.fact for c in second.view().candidates] == [CAL]
    pending = first.view()
    assert second.review(pending.ticket, [0], confirmed=True) == ()
    current[0] = replace(GRANT, consent=False)
    assert first.view() is None and first.review(pending.ticket, [0], confirmed=True) == ()


def test_conflict_visible_not_accepted():
    conflict = replace(MAIL, text="Pump not repaired", source_kind="document", source_id="doc",
                       citation="https://example.invalid/doc")
    pilot, _, _ = session(provider=SyntheticProvider((MAIL, conflict, CAL)))
    assert lookup(pilot) == "review"
    pending = pilot.view()
    indices = [i for i, c in enumerate(pending.candidates) if c.disagreement]
    assert len(indices) == 2
    assert pilot.review(pending.ticket, indices, confirmed=True) == ()


@pytest.mark.parametrize("failures, expected, calls", [
    (("not_submitted",), "review", 2),
    (("not_submitted", "not_submitted"), "unavailable", 2),
    (("quota",), "quota", 1), (("denied",), "denied", 1),
    (("private exception payload",), "unavailable", 1),
])
def test_bounded_retry_and_sanitized_outcome(failures, expected, calls, caplog):
    pilot, provider, _ = session(provider=SyntheticProvider((MAIL,), failures))
    assert lookup(pilot) == expected and provider.calls == calls
    assert "private exception payload" not in caplog.text
    if expected != "review":
        assert pilot.view() is None


def test_attempt_cap_and_timeout_no_retry():
    pilot, provider, _ = session(policy=replace(POLICY, max_attempts=1),
                                 provider=SyntheticProvider(failures=("not_submitted",)))
    assert lookup(pilot) == "quota" and provider.calls == 1
    assert lookup(pilot) == "quota" and provider.calls == 1
    pilot, provider, _ = session(policy=replace(POLICY, timeout_seconds=.01),
                                 provider=SyntheticProvider((MAIL,), delay=.5))
    assert lookup(pilot) == "timeout" and provider.calls == 1 and pilot.view() is None


def test_cancel_scope_switch_and_revoke_during_request():
    async def run():
        pilot, provider, current = session(provider=SyntheticProvider((MAIL,), delay=.02))
        task = asyncio.create_task(pilot.lookup(requested=True))
        await asyncio.sleep(0)
        assert await pilot.lookup(requested=True) == "busy"
        pilot.bind("u1", replace(SCOPE, revision="other"))
        pilot.bind("u1", SCOPE)
        assert await task == "cancelled" and pilot.view() is None
        task = asyncio.create_task(pilot.lookup(requested=True))
        await asyncio.sleep(0)
        current[0] = replace(GRANT, consent=False)
        assert await task == "denied" and pilot.view() is None
        assert provider.calls == 2
    asyncio.run(run())


def test_empty_or_wrong_scope_not_no_activity():
    pilot, provider, current = session(provider=SyntheticProvider(()))
    assert lookup(pilot) == "no_evidence" and provider.calls == 1
    assert pilot.view().candidates == ()
    pilot.bind("u1", replace(SCOPE, revision="changed"))
    assert lookup(pilot) == "denied" and provider.calls == 1
    assert pilot.view() is None
