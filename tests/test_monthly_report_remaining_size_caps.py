import importlib

import pytest


@pytest.mark.parametrize(
    "module,attr,env,default_mb",
    [
        ("app.reference_preview", "MAX_REFERENCE_PREVIEW_BYTES", "MSAPO_MAX_REFERENCE_PREVIEW_MB", 100),
        ("app.monthly_report_render_profile", "MAX_PDF_BYTES", "MSAPO_MAX_RENDER_PROFILE_PDF_MB", 100),
        ("app.monthly_report_preview", "MAX_PREVIEW_BYTES", "MSAPO_MAX_PREVIEW_MB", 50),
    ],
)
def test_cap_default_and_env_override(monkeypatch, module, attr, env, default_mb):
    monkeypatch.delenv(env, raising=False)
    assert getattr(importlib.reload(importlib.import_module(module)), attr) == default_mb * 1024 * 1024
    monkeypatch.setenv(env, "200")
    assert getattr(importlib.reload(importlib.import_module(module)), attr) == 200 * 1024 * 1024
    monkeypatch.setenv(env, "junk")
    assert getattr(importlib.reload(importlib.import_module(module)), attr) == default_mb * 1024 * 1024
    monkeypatch.delenv(env, raising=False)
    importlib.reload(importlib.import_module(module))
