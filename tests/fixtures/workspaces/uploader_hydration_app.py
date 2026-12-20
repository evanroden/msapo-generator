"""Disposable native-uploader geometry fixture; no report or shared storage."""
import hashlib
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import streamlit as st

base = Path(os.environ.get("EPC_DATA_DIR", "")).resolve()
marker = base / "uploader-hydration-synthetic-only.marker"
if (os.environ.get("EPC_UPLOADER_HYDRATION_FIXTURE") != "1" or not marker.is_file()
        or marker.read_text(encoding="ascii") != "synthetic-uploader-hydration-v1"):
    st.error("This fixture requires disposable synthetic storage.")
    st.stop()

st.set_page_config(page_title="Synthetic upload loading check", layout="wide")
from app.monthly_report_native_loading import reserve_empty_uploader

controls = (ROOT / "app" / "native_controls.css").read_text(encoding="utf-8")
width_rule = '.st-key-hydration_group{max-width:288px;}' if st.query_params.get('narrow') == '1' else ''
st.html('<style>' + controls + '\n[data-testid="stMainBlockContainer"]{padding:0 1rem !important;}'
        + width_rule + '</style>')
received = []
with st.container(key="hydration_group"):
    st.text_input("Keep this edit", key="synthetic_edit")
    for index, (label, visibility) in enumerate((
        ("Thermal capacity file", "visible"),
        ("Equipment service evidence and inspection pages", "visible"),
        ("Progress photos", "collapsed"),
    )):
        key = f"hydration_upload_{index}"
        reserve_empty_uploader(key, label, label_visibility=visibility)
        files = st.file_uploader(label, type=["pdf", "docx"], accept_multiple_files=True,
                                 key=key, label_visibility=visibility)
        st.button("Following control " + str(index), key=f"following_{index}")
        for item in files:
            received.append((item.name, hashlib.sha256(item.getvalue()).hexdigest()))
for name, digest in received:
    st.caption(f"Received {name}: {digest}")
