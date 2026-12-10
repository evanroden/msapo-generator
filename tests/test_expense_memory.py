import sqlite3

from app.memory import (
    expense_approvers,
    record_expense_approver,
    record_expense_profile,
    remembered_expense_employee_number,
    remembered_expense_profile,
)


def _profile(name: str = "Synthetic Employee") -> dict[str, str]:
    return {
        "employee_name": name,
        "employee_number": "TEST-1001",
        "employee_home_bu": "695",
        "approver_name": "RRH Test Director",
        "approver_email": "rrh.director@example.invalid",
        "mail_destination": "home",
        "satellite_office": "",
        "allocation_kind": "job",
        "job_number": "RRH-695400022-O&M",
        "service_center": "",
        "account_cost_type": "01AMA",
        "cost_code_or_wo_type": "5490",
        "work_order_number": "",
        "company_number": "",
        "department_number": "",
        "ou_number": "",
        "gl_account_number": "",
    }


def test_expense_profile_is_remembered_only_for_same_browser_and_account(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    assert record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=_profile(),
    )

    result = remembered_expense_profile(
        "browser-a", "Rochester Regional Health"
    )
    assert result["employee_name"] == "Synthetic Employee"
    assert result["employee_number"] == "TEST-1001"
    assert result["job_number"] == "RRH-695400022-O&M"
    assert remembered_expense_profile("browser-b", "Rochester Regional Health") == {}
    assert remembered_expense_profile("browser-a", "Tulane") == {}

    with sqlite3.connect(tmp_path / "epc_memory.db") as connection:
        device_hash = connection.execute(
            "SELECT device_hash FROM device_expense_profiles"
        ).fetchone()[0]
    assert device_hash != "browser-a"
    assert len(device_hash) == 64


def test_latest_verified_expense_profile_replaces_old_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=_profile("First Name"),
    )

    assert record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=_profile("Correct Name"),
    )

    result = remembered_expense_profile(
        "browser-a", "Rochester Regional Health"
    )
    assert result["employee_name"] == "Correct Name"
    with sqlite3.connect(tmp_path / "epc_memory.db") as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM device_expense_profiles"
        ).fetchone()[0] == 1


def test_expense_profile_rejects_invalid_identity_or_email(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    invalid = _profile()
    invalid["approver_email"] = "invalid"

    assert not record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=invalid,
    )
    assert not record_expense_profile(
        device_token="",
        account="Rochester Regional Health",
        values=_profile(),
    )
    assert not (tmp_path / "epc_memory.db").exists()


def test_employee_number_is_recalled_by_name_not_just_latest_profile(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    first = _profile("First Employee")
    first["employee_number"] = "TEST-1001"
    second = _profile("Second Employee")
    second["employee_number"] = "TEST-2002"

    assert record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=first,
    )
    assert record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=second,
    )

    assert remembered_expense_employee_number(
        "browser-a", "Rochester Regional Health", "  FIRST employee "
    ) == "TEST-1001"
    assert remembered_expense_employee_number(
        "browser-a", "Rochester Regional Health", "Second Employee"
    ) == "TEST-2002"
    assert remembered_expense_employee_number(
        "browser-b", "Rochester Regional Health", "First Employee"
    ) == ""
    assert remembered_expense_employee_number(
        "browser-a", "Tulane", "First Employee"
    ) == ""


def test_employee_number_mapping_is_corrected_after_confirmed_regeneration(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    original = _profile("Synthetic Employee")
    corrected = dict(original, employee_number="TEST-9999")

    record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=original,
    )
    record_expense_profile(
        device_token="browser-a",
        account="Rochester Regional Health",
        values=corrected,
    )

    assert remembered_expense_employee_number(
        "browser-a", "Rochester Regional Health", "Synthetic Employee"
    ) == "TEST-9999"


def test_expense_approver_directory_is_account_scoped_and_available_after_one_use(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    assert record_expense_approver(
        account="Rochester Regional Health",
        approver_name="First Administrator",
        approver_email="first@example.invalid",
        context_id="report-1",
    ) == 1
    assert expense_approvers("Rochester Regional Health") == [
        ("First Administrator", "first@example.invalid")
    ]
    assert expense_approvers("Tulane") == []


def test_expense_approver_reruns_are_idempotent_and_corrections_replace_history(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    for _ in range(3):
        assert record_expense_approver(
            account="Rochester Regional Health",
            approver_name="Wrong Administrator",
            approver_email="wrong@example.invalid",
            context_id="same-report",
        ) == 1
    assert record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Correct Administrator",
        approver_email="correct@example.invalid",
        context_id="same-report",
    ) == 1

    assert expense_approvers("Rochester Regional Health") == [
        ("Correct Administrator", "correct@example.invalid")
    ]
    with sqlite3.connect(tmp_path / "epc_memory.db") as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM expense_approver_events"
        ).fetchone()[0] == 1


def test_expense_approver_email_correction_updates_the_name_mapping(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Known Administrator",
        approver_email="old@example.invalid",
        context_id="same-report",
    )
    record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Known Administrator",
        approver_email="new@example.invalid",
        context_id="same-report",
    )

    assert expense_approvers("Rochester Regional Health") == [
        ("Known Administrator", "new@example.invalid")
    ]


def test_same_name_with_two_emails_remains_two_approver_identities(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Alex Smith",
        approver_email="alex.one@example.invalid",
        context_id="report-one",
    )
    record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Alex Smith",
        approver_email="alex.two@example.invalid",
        context_id="report-two",
    )

    assert set(expense_approvers("Rochester Regional Health")) == {
        ("Alex Smith", "alex.one@example.invalid"),
        ("Alex Smith", "alex.two@example.invalid"),
    }


def test_expense_approver_rejects_incomplete_or_malformed_values(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    assert record_expense_approver(
        account="Rochester Regional Health",
        approver_name="Known Administrator",
        approver_email="not-an-email",
        context_id="report-1",
    ) == 0
    assert record_expense_approver(
        account="",
        approver_name="Known Administrator",
        approver_email="known@example.invalid",
        context_id="report-1",
    ) == 0
    assert not (tmp_path / "epc_memory.db").exists()


def test_expense_approver_event_recovers_if_its_directory_row_is_missing(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    values = {
        "account": "Rochester Regional Health",
        "approver_name": "Known Administrator",
        "approver_email": "known@example.invalid",
        "context_id": "same-report",
    }
    assert record_expense_approver(**values) == 1
    with sqlite3.connect(tmp_path / "epc_memory.db") as connection:
        connection.execute("DELETE FROM expense_approvers")
        connection.commit()

    assert record_expense_approver(**values) == 1
    assert expense_approvers("Rochester Regional Health") == [
        ("Known Administrator", "known@example.invalid")
    ]


def test_legacy_name_only_approver_schema_is_migrated_in_place(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    database = tmp_path / "epc_memory.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE expense_approvers (
                account_key TEXT NOT NULL,
                approver_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                email TEXT NOT NULL,
                use_count INTEGER NOT NULL DEFAULT 0,
                last_used REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (account_key, approver_key)
            );
            CREATE TABLE expense_approver_events (
                account_key TEXT NOT NULL,
                context_id TEXT NOT NULL,
                approver_key TEXT NOT NULL,
                recorded_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (account_key, context_id)
            );
            INSERT INTO expense_approvers VALUES
                ('rochester regional health','alex smith','Alex Smith',
                 'alex@example.invalid',2,100);
            INSERT INTO expense_approver_events VALUES
                ('rochester regional health','old-report','alex smith',100);
            """
        )

    # The legacy row survives the migration but is NOT offered: it predates
    # director routing, so it is a contract administrator (role '').
    assert expense_approvers("Rochester Regional Health") == []
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT display_name,email,use_count,role FROM expense_approvers"
        ).fetchall() == [("Alex Smith", "alex@example.invalid", 2, "")]
        primary_key = tuple(
            row[1]
            for row in sorted(
                connection.execute("PRAGMA table_info(expense_approvers)"),
                key=lambda row: row[5],
            )
            if row[5]
        )
        event_email = connection.execute(
            "SELECT email FROM expense_approver_events WHERE context_id='old-report'"
        ).fetchone()[0]
    assert primary_key == ("account_key", "approver_key", "email")
    assert event_email == "alex@example.invalid"


def test_confirmed_expense_coding_persists_and_is_isolated(monkeypatch, tmp_path):
    from app import memory
    for mount in ("render-local", "azure-volume"):
        storage = tmp_path / mount
        monkeypatch.setenv("EPC_DATA_DIR", str(storage))
        key = ("browser-a", "Demo Contract", "Facilities", "Demo Employee", "007", None)
        saved = ("00420001", "01DEM", "0004")
        assert memory.record_expense_coding(*key, saved)
        assert memory.remembered_expense_coding(*key) == saved
        for index, changed in enumerate(("browser-b", "Demo Two", "Development",
                                         "Different Employee", "008", 2)):
            other = (*key[:index], changed, *key[index + 1:])
            assert memory.remembered_expense_coding(*other) == ()
        assert not memory.record_expense_coding(*key, ("00420001", "", "0004"))
        with sqlite3.connect(storage / "epc_memory.db") as conn:
            row = conn.execute("SELECT * FROM device_expense_coding").fetchone()
        assert row[2:] == saved
        assert len(row[0]) == len(row[1]) == 64


def test_coding_recall_exact_scope_and_catalog_revision(monkeypatch, tmp_path):
    import json
    from app import memory
    from app.expense_coding import CATALOG_ENV
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    job = {"id": "00-42.01", "label": "Synthetic", "travel_type": "00-A", "travel_code": "01/02"}
    scopes = [{"account": name, "division": "Demo", "jobs": [dict(job)]}
              for name in ("Demo Branch", "Demo  Branch")]
    monkeypatch.setenv(CATALOG_ENV, json.dumps(scopes))
    key = ("personal-browser", "Demo Branch", "Demo", "Demo Employee", "007", None)
    saved = ("00-42.01", "00-A", "01/02")
    assert memory.record_expense_coding(*key, saved)
    assert memory.remembered_expense_coding(*key) == saved
    assert memory.remembered_expense_coding(key[0], "Demo  Branch", *key[2:]) == ()
    scopes[0]["jobs"][0]["travel_code"] = "03/04"
    monkeypatch.setenv(CATALOG_ENV, json.dumps(scopes))
    assert memory.remembered_expense_coding(*key) == ()
    assert memory.remembered_expense_coding(key[0], "Demo  Branch", *key[2:]) == ()


def test_coding_persists_across_process_restart_but_not_between_roots(monkeypatch, tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from app.expense_coding import CATALOG_ENV
    script = """
import sys
from app import memory
key = ("personal-browser", "Demo Branch", "Facilities", "Demo Employee", "007", None)
mode, expected = sys.argv[1:]
if mode == "save":
    assert memory.record_expense_coding(*key, ("00-42.01", "00-A", expected))
else:
    assert memory.remembered_expense_coding(*key) == (("00-42.01", "00-A", expected) if expected else ())
    assert memory.remembered_expense_coding(key[0], key[1], "Development", *key[3:]) == ()
    assert memory.remembered_expense_coding(key[0], key[1], key[2], "Other Employee", "008", None) == ()
"""
    root = Path(__file__).resolve().parents[1]
    def run(host, mode, expected):
        env = dict(os.environ, EPC_DATA_DIR=str(tmp_path / host))
        env.pop(CATALOG_ENV, None)
        subprocess.run([sys.executable, "-c", script, mode, expected],
                       cwd=root, env=env, check=True, capture_output=True, text=True, timeout=30)
    for host, code in (("render-isolated", "01/02"), ("azure-isolated", "03/04")):
        run(host, "read", "")
        run(host, "save", code)
        run(host, "read", code)
    run("render-isolated", "read", "01/02")
    run("azure-isolated", "read", "03/04")


def test_legacy_profile_survives_additive_coding_table_and_old_draft_keys_are_not_reused(monkeypatch, tmp_path):
    import hashlib
    from app import memory
    from app.expense_coding import CATALOG_ENV
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(CATALOG_ENV, raising=False)
    device, account, name = "personal-browser", "Rochester Regional Health", "Synthetic Employee"
    profile = _profile(name)
    assert record_expense_profile(device_token=device, account=account, values=profile)
    # Model a deployed pre-feature database, not a reset or a replacement.
    with sqlite3.connect(tmp_path / "epc_memory.db") as conn:
        conn.execute("DROP TABLE device_expense_coding")
    key = (device, account, "", name, profile["employee_number"], 1)
    assert memory.remembered_expense_coding(*key) == ()
    assert remembered_expense_profile(device, account)["employee_number"] == profile["employee_number"]
    old_fields = (memory._account_key(account), "", memory._requester_key(name),
                  profile["employee_number"], "1")
    old_scope = hashlib.sha256(repr(old_fields).encode("utf-8")).hexdigest()
    old_coding = ("00420001", "00-A", "01/02")
    with sqlite3.connect(tmp_path / "epc_memory.db") as conn:
        conn.execute("INSERT INTO device_expense_coding VALUES (?,?,?,?,?)",
                     (memory._device_hash(device), old_scope, *old_coding))
    assert memory.remembered_expense_coding(*key) == ()
    reviewed = ("00420002", "00-B", "03/04")
    assert memory.record_expense_coding(*key, reviewed)
    assert memory.remembered_expense_coding(*key) == reviewed
    assert remembered_expense_profile(device, account)["employee_number"] == profile["employee_number"]
