from app import expense_ui, memory
from test_expense_workspace_isolation import ACCOUNT, ACCOUNT_TOKEN, _field, _receipt, _session, isolated_expenses

HOME = f"expense_employee_home_bu_code_{ACCOUNT_TOKEN}"
NAME = f"expense_employee_name_{ACCOUNT_TOKEN}"
MANAGER = f"expense_manager_email_{ACCOUNT_TOKEN}"


def scoped(monkeypatch):
    monkeypatch.setenv("EPC_EXPENSE_CODING_JSON",
        '[{"account":"Rochester Regional Health","division":"Facilities","jobs":[{"id":"00420001","label":"Synthetic"}]}]')


def test_open_session_employee_change_keeps_receipt_not_coding(isolated_expenses, monkeypatch):
    scoped(monkeypatch)
    receipt_id, payload = _receipt("white")
    app = _session(isolated_expenses, "A", [(receipt_id, "synthetic.png", payload)])
    next(x for x in app.selectbox if x.label == "Division to charge *").select("Facilities").run()
    token = receipt_id[:12]
    prefix = expense_ui._receipt_coding_prefix(token, ACCOUNT, "Facilities")
    _field(app, HOME).set_value("00072").run()
    _field(app, prefix + "_cost_code").set_value("0009").run()
    _field(app, f"expense_amount_{token}").set_value("31.50").run()
    next(x for x in app.toggle if x.label == "Include reimbursable business mileage").set_value(True).run()
    mileage = next(x.key for x in app.number_input if x.label == "Business miles *")
    next(x for x in app.number_input if x.key == mileage).set_value(12.5).run()
    mileage_code = next(x.key for x in app.text_input if "_mileage_" in x.key and x.key.endswith("_cost_code"))
    _field(app, mileage_code).set_value("0099").run()
    _field(app, NAME).set_value("  SYNTHETIC EMPLOYEE A  ").run()
    assert _field(app, HOME).value == "00072"
    assert _field(app, prefix + "_cost_code").value == "0009"
    assert _field(app, mileage_code).value == "0099"
    _field(app, NAME).set_value("Synthetic Other Person").run()
    assert not app.exception
    assert _field(app, HOME).value == ""
    assert _field(app, MANAGER).value == ""
    assert _field(app, prefix + "_cost_code").value == ""
    assert _field(app, f"expense_amount_{token}").value == "31.50"
    assert _field(app, mileage_code).value == ""
    assert next(x for x in app.number_input if x.key == mileage).value == 12.5
    app.run()
    assert _field(app, prefix + "_cost_code").value == ""
    assert _field(app, mileage_code).value == ""


def test_fresh_session_exact_home_bu_recall(isolated_expenses, monkeypatch):
    scoped(monkeypatch)
    assert memory.record_expense_profile(device_token="A", account=ACCOUNT, values={
        "employee_name":"Synthetic Employee A", "employee_number":"TEST-A", "employee_home_bu":"00072"})
    app = _session(isolated_expenses, "A", [])
    assert _field(app, HOME).value == "00072"


def test_generation_then_fresh_session_exports_exact_codes(isolated_expenses, monkeypatch):
    import tempfile
    from decimal import Decimal
    from io import BytesIO
    from openpyxl import load_workbook
    from app.expense_report import ExpensePackage, build_expense_workbook

    scoped(monkeypatch)
    monkeypatch.setattr(tempfile, "tempdir", str(isolated_expenses["root"]))
    receipt_id, payload = _receipt("blue")
    originals = [(receipt_id, "synthetic.png", payload)]
    outputs = []
    def build(details, items, *, mileage_items):
        data = build_expense_workbook(details, items, mileage_items=mileage_items)
        outputs.append(data)
        return ExpensePackage(basename="synthetic", workbook_bytes=data, pdf_bytes=None,
                              total=Decimal("30.00"), receipt_count=1)
    monkeypatch.setattr(expense_ui, "build_expense_package", build)

    prefix = expense_ui._receipt_coding_prefix(receipt_id[:12], ACCOUNT, "Facilities")
    def start():
        app = _session(isolated_expenses, "A", originals)
        next(x for x in app.selectbox if x.label == "Division to charge *").select("Facilities").run()
        return app

    def generate(app, remember=False):
        next(x for x in app.checkbox if x.label.startswith("I confirm this generated")).set_value(True).run()
        if remember:
            next(x for x in app.checkbox if x.label.startswith("Remember this job")).set_value(True).run()
        generate = next(x for x in app.button if x.key == "generate_expense_package")
        assert not generate.disabled, [w.value for w in app.warning]
        generate.click().run()
        assert not app.exception

    a = start()
    _field(a, HOME).set_value("00072").run()
    _field(a, prefix + "_account_cost_type").set_value("00A").run()
    _field(a, prefix + "_cost_code").set_value("0009").run()
    generate(a, remember=True)
    assert outputs, [e.value for e in a.error]
    assert memory.remembered_expense_profile("A", ACCOUNT).get("employee_home_bu") == "00072"
    b = start()
    assert _field(b, HOME).value == "00072"
    assert _field(b, prefix + "_cost_code").value == "0009"
    generate(b)
    assert len(outputs) == 2
    for data in outputs:
        sheet = load_workbook(BytesIO(data)).worksheets[0]
        for pos, expected in (("K5","00072"),("I24","00420001"),("J24","00A"),("K24","0009")):
            assert sheet[pos].value == expected and sheet[pos].data_type == "s"
