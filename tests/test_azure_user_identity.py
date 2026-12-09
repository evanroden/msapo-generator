import base64
import json
from pathlib import Path

import pytest

from app.azure_user_identity import azure_user_scope

TENANT = "11111111-1111-4111-8111-111111111111"
USER_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def headers(user=USER_A, tenant=TENANT, extra=(), provider="aad"):
    payload = {"auth_typ": provider, "claims": [
        {"typ": "http://schemas.microsoft.com/identity/claims/tenantid", "val": tenant},
        {"typ": "http://schemas.microsoft.com/identity/claims/objectidentifier", "val": user},
        *extra,
    ]}
    return {"X-MS-CLIENT-PRINCIPAL": base64.b64encode(json.dumps(payload).encode()).decode()}


def test_user_scope_is_stable_across_browsers_and_different_for_users():
    a = azure_user_scope(headers(), TENANT)
    assert len(a) == 32 and int(a, 16) >= 0
    assert azure_user_scope({**headers(), "Cookie": "unrelated"}, TENANT) == a
    assert azure_user_scope(headers(USER_B), TENANT) != a
    assert azure_user_scope(headers(USER_A.upper()), TENANT.upper()) == a


@pytest.mark.parametrize("bad", [
    {}, {"x-ms-client-principal": "not base64"},
    {"x-ms-client-principal": base64.b64encode(b"[]").decode()},
    headers(provider="github"), headers(tenant="22222222-2222-4222-8222-222222222222"),
    headers(user="not-a-uuid"),
    headers(extra=[{"typ": "oid", "val": USER_B}]),
    headers(extra=[{"typ": "tid", "val": "22222222-2222-4222-8222-222222222222"}]),
    headers(extra=[{"typ": "oid", "val": "invalid"}]),
    headers(extra=[{"typ": [], "val": "invalid"}]),
])
def test_missing_invalid_foreign_or_conflicting_identity_fails_closed(bad):
    assert azure_user_scope(bad, TENANT) == ""


def test_multiple_header_variants_and_invalid_tenant_fail_closed():
    valid = headers()
    assert azure_user_scope({**valid, "x-ms-client-principal": valid["X-MS-CLIENT-PRINCIPAL"]}, TENANT) == ""
    assert azure_user_scope(valid, "") == ""
    assert azure_user_scope({"x-ms-client-principal": "a" * 32769}, TENANT) == ""


def test_streamlit_headers_do_not_hide_a_repeated_principal():
    from streamlit.runtime.context import StreamlitHeaders
    principal = headers()["X-MS-CLIENT-PRINCIPAL"]
    assert azure_user_scope(StreamlitHeaders([("X-MS-CLIENT-PRINCIPAL", principal)]), TENANT)
    repeated = StreamlitHeaders([("X-MS-CLIENT-PRINCIPAL", principal),
                                 ("x-ms-client-principal", principal)])
    assert azure_user_scope(repeated, TENANT) == ""


def test_identity_scope_separates_existing_requester_memory(tmp_path, monkeypatch):
    from app import memory
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    a, b = azure_user_scope(headers(), TENANT), azure_user_scope(headers(USER_B), TENANT)
    memory.record_report_preparer(a, "Synthetic Contract", "site-a", "Alice")
    assert memory.remembered_report_preparer(azure_user_scope(headers(), TENANT), "Synthetic Contract", "site-a") == "Alice"
    assert memory.remembered_report_preparer(b, "Synthetic Contract", "site-a") == ""


def test_same_user_reopens_monthly_work_and_stale_tab_cannot_overwrite(tmp_path, monkeypatch):
    from dataclasses import replace
    from app import monthly_report_active_work as active
    from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    a = azure_user_scope(headers(), TENANT)
    same_user_other_browser = azure_user_scope({**headers(), "Cookie": "new"}, TENANT)
    b = azure_user_scope(headers(USER_B), TENANT)
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    scope = (draft.profile.contract, draft.profile.key, draft.period)
    first = active.save(a, draft, expected_revision=0, base_snapshot_revision=0)
    assert active.load(same_user_other_browser, *scope).draft == draft
    assert active.load(b, *scope) is None
    changed = replace(draft, prepared_by="Newer synthetic edit")
    active.save(a, changed, expected_revision=first.revision, base_snapshot_revision=0)
    with pytest.raises(active.ActiveWorkConflict):
        active.save(same_user_other_browser, draft, expected_revision=first.revision, base_snapshot_revision=0)
    assert active.load(a, *scope).draft == changed


def test_ordinary_app_rejects_missing_identity_and_binds_verified_user(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EPC_AZURE_SSO_MEMORY", "1")
    monkeypatch.setenv("EPC_AZURE_TENANT_ID", TENANT)
    context = SimpleNamespace(headers={}, cookies={}, timezone="UTC")
    monkeypatch.setattr(st, "context", context)
    entry = Path(__file__).resolve().parents[1] / "run_web.py"
    app = AppTest.from_file(entry, default_timeout=30).run()
    assert not app.exception
    assert any("signed-in account could not be verified" in item.value for item in app.error)
    assert not app.button

    context.headers = headers()
    app = AppTest.from_file(entry, default_timeout=30).run()
    assert not app.exception
    assert app.session_state["_azure_authenticated_scope"] == azure_user_scope(headers(), TENANT)
    assert any(button.label == "Load synthetic quote" for button in app.button)

    context.headers = headers(USER_B)
    app.run()
    assert any("signed-in account changed" in item.value for item in app.error)
    assert not app.button
