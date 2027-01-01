"""#1800: deployed sites refuse the old test-mode links."""
import pytest

from app import monthly_report_testing as testing


@pytest.mark.parametrize("marker", ("RENDER", "CONTAINER_APP_NAME", "WEBSITE_SITE_NAME"))
def test_hosted_sites_have_no_test_mode(monkeypatch, marker):
    monkeypatch.setenv(marker, "true")
    assert not testing.test_mode_available()


def test_local_runs_keep_the_test_namespace(monkeypatch):
    for marker in testing._HOSTED_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    assert testing.test_mode_available()


@pytest.mark.parametrize("mode", ("isolated", "fixtures", "logo-recovery"))
def test_hosted_test_link_stops_before_any_report(monkeypatch, tmp_path, mode):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RENDER", "true")
    app = AppTest.from_string("""
from app.monthly_report_ui import render_monthly_report_workflow
render_monthly_report_workflow("0" * 32)
""", default_timeout=30)
    app.query_params["monthly_qa"] = mode
    app.run()
    assert not app.exception
    assert [item.value for item in app.info] == [
        "This site has no test mode. Open the Monthly report to continue."]
    assert not app.selectbox and not app.button
