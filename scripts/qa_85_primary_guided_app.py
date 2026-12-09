"""Local-only synthetic wrapper for the ordinary guided first-upload route."""
from datetime import date
import faulthandler
from pathlib import Path
import ipaddress
import os
import signal
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
data = Path(os.environ.get('EPC_DATA_DIR', '')).resolve()
marker = data / '.msapo-synthetic-only'
if (os.environ.get('MSAPO_PRIMARY_SYNTHETIC') != '1'
        or not marker.is_file() or marker.read_text(encoding='utf-8').strip() != 'synthetic-only'):
    raise ValueError('This fixture requires an explicit disposable synthetic data root.')

import streamlit as st
from app.monthly_report_testing import isolated
from app import monthly_report_qa_fixture as fixture
from app import monthly_report_guided as guided
from app.monthly_report_ui import _field, _move

if not getattr(sys, '_msapo_primary_synthetic_guard', False):
    # The isolated QA sampler can request only a Python stack dump after the
    # synthetic browser disconnects. The app has already required its marked
    # disposable root above; no private source bytes are printed.
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    def audit(event, args):
        if event not in {'socket.connect', 'socket.getaddrinfo'}:
            return
        address = args[1] if event == 'socket.connect' else args[0]
        host = address[0] if isinstance(address, tuple) else address
        if host in {'localhost', '127.0.0.1', '::1', None}:
            return
        try:
            if ipaddress.ip_address(str(host)).is_loopback:
                return
        except ValueError:
            pass
        raise AssertionError('Synthetic test blocked external network access.')
    sys.addaudithook(audit)
    from app import monthly_report_ai, ocr, smartsheet
    def denied(*args, **kwargs):
        raise AssertionError('Synthetic test blocked an external service.')
    monthly_report_ai.request_json = denied
    ocr._ocr_request = denied
    smartsheet.submit_po = denied
    sys._msapo_primary_synthetic_guard = True

guided.operator_today = lambda timezone: date(2026, 10, 15)
st.caption('Local synthetic primary-upload verification')
with isolated('a' * 32):
    fixture._seed_profile()
    guided.render_guided_workflow('a' * 32, '', _field, _move)
