import importlib


def test_library_and_directory_caps_follow_environment(monkeypatch):
    import app.monthly_report_library as lib
    import app.monthly_report_directory as d
    try:
        monkeypatch.setenv("MSAPO_MAX_LIBRARY_ASSET_MB", "64")
        monkeypatch.setenv("MSAPO_MAX_DIRECTORY_UPLOAD_MB", "60")
        importlib.reload(lib)
        assert lib.MAX_ASSET_BYTES == 64 * 1024 * 1024
        importlib.reload(d)
        assert d.MAX_UPLOAD_BYTES == 60 * 1024 * 1024
    finally:
        monkeypatch.undo()
        importlib.reload(lib)
        importlib.reload(d)
        assert lib.MAX_ASSET_BYTES == 30 * 1024 * 1024
