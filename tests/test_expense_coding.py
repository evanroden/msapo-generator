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
