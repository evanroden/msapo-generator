"""Synthetic evidence extraction and scoped catalog controls."""

from openpyxl import Workbook

from app.expense_coding import CATALOG_ENV, catalog, expense_jobs
from scripts.inspect_expense_coding import main


def test_private_candidate_extract_excludes_personnel_and_refuses_overwrite(tmp_path):
    active = Workbook()
    active.active.title = "Active Jobs"
    active.active.append([None, "Project", "Site", "Job", "Insurance", "Uniform", "Pager", "Travel", "Employee"])
    active.active.append([None, "Demo", "Demo North", 420001, "Excluded-A", "Excluded-B",
                          "Excluded-C", "00420001.0005.01DEM", "Excluded-Person"])
    active.active["D2"].number_format = "00000000"
    active.active.append([None, "Demo", "Bad Formula", '=1+3'])
    active.create_sheet("Development Jobs").append([None, "Project", "Job"])
    active["Development Jobs"].append([None, "Demo Development", "00420009"])
    one = tmp_path / "overhead.xlsx"
    active.save(one)

    setup = Workbook()
    setup.active.title = "WBS"
    setup.active["A5"] = "Area of work"
    setup.active["B5"] = "Activity code"
    setup.active["D5"] = "Description"
    setup.active["A6"] = "03A"
    setup.active["B6"] = "DEMO"
    setup.active["D6"] = "Demo WBS"
    setup.create_sheet("AJ Import")["A1"] = "Excluded-Setup"
    two = tmp_path / "setup.xlsm"
    setup.save(two)
    target = tmp_path / "private.json"
    main([str(one), str(two), str(target)])
    result = target.read_text()
    import json
    data = json.loads(result)
    assert data["status"] == "CANDIDATES_ONLY_DO_NOT_DEPLOY"
    assert data["active_jobs"] == [
        {"row": 2, "project": "Demo", "site": "Demo North", "job_id": "00420001",
         "travel_candidate": {"object_candidate": "0005", "type_candidate": "01DEM"}}
    ]
    assert len(data["development_jobs"]) == 1 and len(data["wbs_reference"]) == 1
    assert "Excluded" not in result
    assert target.stat().st_mode & 0o077 == 0
    import pytest
    with pytest.raises(SystemExit):
        main([str(one), str(two), str(target)])
    assert target.read_text() == result


def test_exact_scope_never_falls_back_to_the_entire_purchase_order_catalog(monkeypatch):
    monkeypatch.delenv(CATALOG_ENV, raising=False)
    assert expense_jobs("Unknown contract") == ()
    assert 0 < len(expense_jobs("Rochester Regional Health")) < 10
    monkeypatch.setenv(CATALOG_ENV, '[{"account":"Demo", "division":"East", "jobs":[{"id":42,"label":"Bad"}]}]')
    assert catalog() == ((), True)
    assert expense_jobs("Rochester Regional Health") == ()


def test_exact_punctuated_identifier_and_no_approximate_legacy_mapping(monkeypatch):
    import json
    from app.expense_coding import expense_job_identifier
    monkeypatch.delenv(CATALOG_ENV, raising=False)
    assert expense_jobs("Rochester Regional Health Unmapped") == ()
    monkeypatch.setenv(CATALOG_ENV, json.dumps([
        {"account": "Demo Branch", "division": "Demo",
         "jobs": [{"id": "00-42.01", "label": "Synthetic",
                   "travel_type": "00-A", "travel_code": "01/02"}]},
    ]))
    assert expense_jobs("Demo Branch", "Demo") == ("00-42.01",)
    assert expense_jobs("Demo Branch", "demo") == ()
    assert expense_jobs("Demo Branch Other", "Demo") == ()
    assert expense_job_identifier("00-42.01") == "00-42.01"
    assert expense_job_identifier("=00-42.01") is None


def test_project_only_candidate_dotted_job_and_schema_drift(tmp_path):
    import json
    import pytest
    from scripts.inspect_expense_coding import extract
    active = Workbook()
    active.active.title = "Active Jobs"
    active.active.append([None, "PROJECT", "SERVICE SITE", "JOB# ", None, None, None, "TRAVEL"])
    active.active.append([None, "Demo branch", None, "00-42.01", None, None, None,
                          "00-42.01.01/02.00-A"])
    active.create_sheet("Development Jobs").append([None, "PROJECT", "JOB# "])
    one = tmp_path / "one.xlsx"
    active.save(one)
    setup = Workbook()
    setup.active.title = "WBS"
    setup.active["A5"] = "AREA OF WORK"
    setup.active["B5"] = "Activity Code"
    setup.active["D5"] = "Description"
    two = tmp_path / "two.xlsm"
    setup.save(two)
    data = extract(one, two)
    assert data["status"] == "CANDIDATES_ONLY_DO_NOT_DEPLOY"
    assert data["active_jobs"] == [{"row": 2, "project": "Demo branch", "site": "",
                                   "job_id": "00-42.01",
                                   "travel_candidate": {"object_candidate": "01/02", "type_candidate": "00-A"}}]
    active.active["D1"] = "Unapproved shifted column"
    active.save(one)
    with pytest.raises(ValueError, match="Unexpected lookup workbook header"):
        extract(one, two)


def test_deactivated_scope_is_a_deny_not_a_global_catalog_failure(monkeypatch):
    import json
    monkeypatch.setenv(CATALOG_ENV, json.dumps([
        {"account": "Rochester Regional Health", "division": "Demo disabled", "jobs": []},
        {"account": "Demo Branch", "division": "Demo active",
         "jobs": [{"id": "00-42.01", "label": "Synthetic"}]},
    ]))
    assert not catalog()[1]
    assert expense_jobs("Rochester Regional Health", "Demo disabled") == ()
    assert expense_jobs("Rochester Regional Health") == ()
    assert expense_jobs("ROCHESTER REGIONAL HEALTH") == ()
    assert expense_jobs("Demo Branch", "Demo active") == ("00-42.01",)
