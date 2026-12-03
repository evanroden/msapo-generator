"""Size caps are raised and configurable by environment setting."""
from app.monthly_report_size_limits import MB, limit_bytes


def test_default_when_unset(monkeypatch):
    monkeypatch.delenv("MSAPO_TEST_LIMIT_MB", raising=False)
    assert limit_bytes("MSAPO_TEST_LIMIT_MB", 100) == 100 * MB


def test_environment_raises_the_limit(monkeypatch):
    monkeypatch.setenv("MSAPO_TEST_LIMIT_MB", "250")
    assert limit_bytes("MSAPO_TEST_LIMIT_MB", 100) == 250 * MB


def test_bad_values_fall_back(monkeypatch):
    for bad in ("", "abc", "0", "-5", "inf", "nan", "1e400", "-inf"):
        monkeypatch.setenv("MSAPO_TEST_LIMIT_MB", bad)
        assert limit_bytes("MSAPO_TEST_LIMIT_MB", 100) == 100 * MB


def test_source_caps_are_raised_from_the_old_30_and_180_mb():
    from app import monthly_report_sources as sources
    assert sources.MAX_FILE_BYTES >= 100 * MB
    assert sources.MAX_REPORT_BYTES >= 400 * MB
