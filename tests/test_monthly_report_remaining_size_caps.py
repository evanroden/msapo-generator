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
    # No module reloads: reload replaces class objects in the module dict and
    # breaks exception identity for test modules imported earlier in the same
    # process. The caps are limit_bytes(...) calls; exercise the helper and
    # check the module constant is wired to it.
    from app.monthly_report_size_limits import limit_bytes
    monkeypatch.delenv(env, raising=False)
    assert getattr(importlib.import_module(module), attr) == limit_bytes(env, default_mb)
    assert limit_bytes(env, default_mb) == default_mb * 1024 * 1024
    monkeypatch.setenv(env, "200")
    assert limit_bytes(env, default_mb) == 200 * 1024 * 1024
    monkeypatch.setenv(env, "junk")
    assert limit_bytes(env, default_mb) == default_mb * 1024 * 1024
    monkeypatch.delenv(env, raising=False)
