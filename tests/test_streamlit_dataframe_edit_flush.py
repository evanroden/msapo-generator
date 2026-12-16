"""Native button actions carry earlier cell edits; old frontend generations upgrade safely."""
import json
import subprocess

import pytest

from scripts import patch_streamlit_frontend as compat
from scripts import streamlit_dataframe_edit_flush as repair
from test_streamlit_frontend_compat import bundle


def hook(raw):
    source = raw.decode()
    start = source.index('function Oh(')
    return source[start:source.index('var kh=', start)]


def test_real_native_hook_flushes_pending_edit_before_action(bundle):
    _, scripts = bundle
    sources, members = compat._locked_sources(scripts)
    old = compat._publication(sources, members, False, dataframe_edit_flush=False)
    new = compat._publication(sources, members, False)
    result = subprocess.run(['node', 'tests/dataframe_edit_flush_test.cjs', json.dumps({
        'before': hook(old.payloads[repair.DATAFRAME_BUNDLE]),
        'after': hook(new.payloads[repair.DATAFRAME_BUNDLE]),
    })], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('scalar_date', [False, True])
def test_existing_current_generation_upgrades_without_changing_its_assets(bundle, scalar_date):
    root, scripts = bundle
    sources, members = compat._locked_sources(scripts)
    old = compat._publication(sources, members, scalar_date, dataframe_edit_flush=False)
    for native, raw in old.payloads.items():
        (scripts / old.names[native]).write_bytes(raw)
    (root / 'index.html').write_bytes(compat._publication_html(
        (root / 'index.html').read_bytes(), compat.INDEX_BUNDLE, old, (old,)))
    assert not compat.selected_frontend(root)['dataframe_edit_flush']
    receipt = compat.patch_bundle(root, installed_version='1.61.1')
    assert receipt['dataframe_edit_flush'] and receipt['scalar_date'] is scalar_date
    assert compat.selected_frontend(root)['dataframe_edit_flush']
    assert (scripts / old.names[repair.DATAFRAME_BUNDLE]).read_bytes() == old.payloads[repair.DATAFRAME_BUNDLE]
    assert compat.patch_bundle(root, installed_version='1.61.1')['already_patched']


def test_unrecognized_native_bundle_fails_closed(bundle):
    _, scripts = bundle
    raw = (scripts / repair.DATAFRAME_BUNDLE).read_bytes()
    fixed = repair.repair_dataframe_edit_flush(raw)
    for original, changed in repair.BOUNDARIES:
        assert fixed.count(changed) == 1
        fixed = fixed.replace(changed, original, 1)
    assert fixed == raw
    for bad in (raw + b' ', raw.replace(repair.BOUNDARIES[0][0], b'')):
        with pytest.raises(RuntimeError, match='Unexpected locked DataFrame'):
            repair.repair_dataframe_edit_flush(bad)
