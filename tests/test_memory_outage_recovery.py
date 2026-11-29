"""Learned memory is optional; unavailable storage cannot stop package work."""
import sqlite3
import pytest
from app import memory


def exercise_unavailable():
    assert memory.record_send(contract='TEST ACCOUNT',admin_email='admin@example.invalid') is False
    assert memory.record_vendor_contact(contract='TEST ACCOUNT',vendor='TEST VENDOR',
        contact_name='TEST CONTACT',contact_email='test@example.invalid',context_id='test-event')==0
    assert memory.record_device_account_manager(device_token='test-browser',account='TEST ACCOUNT',
        manager_name='TEST MANAGER',context_id='test-event')==0
    assert memory.suggest_admin_emails('TEST ACCOUNT')==[]
    assert memory.suggest_contacts('TEST ACCOUNT')==[]
    assert memory.vendor_reps('TEST ACCOUNT','TEST VENDOR')==[]
    assert memory.remembered_vendor_contact('TEST ACCOUNT','TEST VENDOR')==('','')
    assert memory.remembered_device_account_manager('test-browser','TEST ACCOUNT')==''
    assert memory.expense_approvers('TEST ACCOUNT')==[]
    assert memory.remembered_expense_profile('test-browser','TEST ACCOUNT')=={}
    assert memory.remembered_expense_employee_number('test-browser','TEST ACCOUNT','TEST EMPLOYEE')==''
    assert memory.remembered_report_preparer('test-browser','TEST ACCOUNT','TEST SITE')==''
    assert memory.remembered_report_preferences('test-browser')==('','')


@pytest.mark.parametrize('state',['corrupt','directory','missing-parent'])
def test_unavailable_memory_returns_safe_defaults_without_changing_bad_storage(monkeypatch,tmp_path,state):
    path=tmp_path/'epc_memory.db'
    if state=='corrupt':path.write_bytes(b'TEST ONLY corrupt database, preserve for recovery')
    elif state=='directory':path.mkdir()
    else:path=tmp_path/'absent'/'epc_memory.db'
    before=path.read_bytes() if path.is_file() else None
    monkeypatch.setattr(memory,'_db_path',lambda:path)
    exercise_unavailable()
    assert (path.read_bytes() if path.is_file() else None)==before


def test_transient_connection_failure_recovers_without_restart_or_cross_account_leak(monkeypatch,tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR',str(tmp_path))
    real=sqlite3.connect
    def failed(*args,**kwargs):raise sqlite3.OperationalError('TEST ONLY disk unavailable')
    monkeypatch.setattr(memory.sqlite3,'connect',failed)
    exercise_unavailable()
    monkeypatch.setattr(memory.sqlite3,'connect',real)
    assert memory.record_vendor_contact(contract='TEST ACCOUNT',vendor='TEST VENDOR',
        contact_name='TEST CONTACT',contact_email='test@example.invalid',context_id='test-event')==1
    assert memory.remembered_vendor_contact('TEST ACCOUNT','TEST VENDOR')==('TEST CONTACT','test@example.invalid')
    assert memory.remembered_vendor_contact('OTHER ACCOUNT','TEST VENDOR')==('','')


def test_saved_contact_and_po_history_operations_fail_empty_during_outage(monkeypatch, tmp_path):
    """An outage after successful reads must not disclose or mutate either account."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    first, second = "Synthetic Account A", "Synthetic Account B"
    vendor = "Fixture Supplier"
    for account, name, email in (
        (first, "Fixture Contact A", "a@example.invalid"),
        (second, "Fixture Contact B", "b@example.invalid"),
    ):
        assert memory.record_vendor_contact(
            contract=account, vendor=vendor, contact_name=name,
            contact_email=email, context_id="fixture-package",
        ) == 1
        assert memory.record_po_history(
            contract=account, context_id="fixture-package", vendor=vendor,
            total="", quote_filename=account + ".pdf",
        )

    contacts_before = {account: memory.saved_vendor_contacts(account)
                       for account in (first, second)}
    history_before = {account: memory.po_history(account)
                      for account in (first, second)}
    assert contacts_before[first][0]["email"] == "a@example.invalid"
    assert contacts_before[second][0]["email"] == "b@example.invalid"
    assert history_before[first][0]["quote_filename"] == first + ".pdf"
    assert history_before[second][0]["quote_filename"] == second + ".pdf"
    row = contacts_before[first][0]

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic connection outage")

    with monkeypatch.context() as outage:
        outage.setattr(memory.sqlite3, "connect", unavailable)
        assert memory.contracts_with_saved_contacts() == []
        for account in (first, second, "Unknown Fixture Account"):
            assert memory.saved_vendor_contacts(account) == []
            assert memory.po_history(account) == []
        assert not memory.correct_vendor_contact(
            first, row["vendor"], row["name"], row["email"],
            new_name="Fixture Replacement", new_email="replacement@example.invalid",
        )
        assert not memory.delete_vendor_contact(
            first, row["vendor"], row["name"], row["email"],
        )

    assert memory.contracts_with_saved_contacts() == sorted([first, second])
    for account in (first, second):
        assert memory.saved_vendor_contacts(account) == contacts_before[account]
        assert memory.po_history(account) == history_before[account]
    assert memory.saved_vendor_contacts("Unknown Fixture Account") == []
    assert memory.po_history("Unknown Fixture Account") == []
