"""Disposable native date field followed by a real action."""
from datetime import date
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import streamlit as st
from app.monthly_report_native_loading import reserve_date_input

st.set_page_config(layout='wide', initial_sidebar_state='collapsed')
st.html('<style>' + (Path(__file__).resolve().parents[3] / 'app/native_controls.css').read_text() + '</style>')
st.title('Synthetic Training date loading')
with st.form('synthetic_training'):
    st.text_input('Training topic', value='Synthetic topic')
    reserve_date_input('synthetic_training_date', 'Training date')
    st.date_input('Training date', value=date(2026, 9, 1), key='synthetic_training_date')
    st.form_submit_button('Save synthetic session')
st.space(600)

def action():
    st.session_state['presses'] = st.session_state.get('presses', 0) + 1

st.button('Record synthetic action', key='date_loading_action', on_click=action)
st.text('Native actions: ' + str(st.session_state.get('presses', 0)))
st.space(400)
