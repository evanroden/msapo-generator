"""Match the pinned native controls while their loading placeholders are visible."""
import hashlib
import json
import re

import streamlit as st


def _selector(key):
    return ".st-key-" + re.sub(r"[^a-zA-Z0-9_-]", "-", key.strip())


def reserve_text_area(key, height):
    if st.__version__ != "1.61.1" or type(height) is not int or height < 68:
        return
    st.html(f'<style>{_selector(key)} > [data-testid="stSkeleton"]'
            '{height:' + str(height) + 'px;}</style>')


def reserve_period_selector(key, label):
    """Match the plain month/year label while the native select module loads.

    The pinned select's placeholder is only its 2.5rem input height. Its visible
    label adds at least 1.5rem plus .25rem spacing, and can wrap on a narrow display.
    Size only the existing aria-hidden skeleton; leave the live widget in flow.
    """
    if st.__version__ != "1.61.1":
        return
    skeleton = _selector(key) + ' > [data-testid="stSkeleton"]'
    caption = json.dumps(label, ensure_ascii=False)
    for char, escaped in (("<", r"\3c "), (">", r"\3e "), ("&", r"\26 ")):
        caption = caption.replace(char, escaped)
    st.html('<style>' + skeleton + '{height:auto;}'
            + skeleton + '::before{content:' + caption + ';display:block;visibility:hidden;'
            'font-size:.875rem;line-height:1.6;min-height:1.5rem;margin-bottom:.25rem;'
            'white-space:normal;word-break:break-word;overflow-wrap:break-word;}'
            + skeleton + '::after{content:"";display:block;height:2.5rem;}</style>')


def reserve_photo_count_slider(key):
    """The pinned photo slider has the same label + 2.5rem track footprint.

    Reuse the version-checked, wrapping label reservation; change only the
    aria-hidden skeleton, never the live slider, value or focus.
    """
    reserve_period_selector(key, "Photos per page")


def reserve_date_input(key, label):
    """Reserve the date label and native field while its lazy module loads.

    Streamlit's pinned placeholder has only the input's height. A later
    editor can otherwise move under a pointer when the label appears. The
    live widget keeps its own layout, focus, values and accessibility.
    """
    if st.__version__ != "1.61.1":
        return
    skeleton = _selector(key) + ' > [data-testid="stSkeleton"]'
    caption = json.dumps(label, ensure_ascii=False)
    for char, escaped in (("<", r"\3c "), (">", r"\3e "), ("&", r"\26 ")):
        caption = caption.replace(char, escaped)
    st.html('<style>' + skeleton + '{height:auto;}'
            + skeleton + '::before{content:' + caption + ';display:block;visibility:hidden;'
            'font-size:.875rem;line-height:1.5;min-height:1.35rem;margin-bottom:.25rem;'
            'white-space:normal;word-break:break-word;overflow-wrap:break-word;}'
            + skeleton + '::after{content:"";display:block;height:2.5rem;}'
            + '@media(max-width:900px),(pointer:coarse){'
            + skeleton + '::after{height:max(2.5rem,48px);}}</style>')


def reserve_empty_uploader(key, label, *, label_visibility="visible"):
    if (st.__version__ != "1.61.1" or st.session_state.get(key)
            or label_visibility not in {"visible", "collapsed"}):
        return
    selector = _selector(key)
    skeleton = selector + ' > [data-testid="stSkeleton"]'
    container = "enfra-upload-" + hashlib.sha256(key.encode()).hexdigest()[:16]
    # CSS text supplies the same wrapping height as the native label. It stays
    # inside Streamlit's aria-hidden skeleton and never becomes a second input.
    caption = json.dumps(label, ensure_ascii=False)
    for char, escaped in (("<", r"\3c "), (">", r"\3e "), ("&", r"\26 ")):
        caption = caption.replace(char, escaped)
    # Match the native label's line height and minimum height. A collapsed
    # native label occupies no space; photo intake uses that variant.
    label_rule = (skeleton + '::before{content:' + caption + ';display:block;visibility:hidden;'
                  'font-size:.875rem;line-height:1.6;min-height:1.5rem;'
                  'margin-bottom:.25rem;white-space:normal;}'
                  if label_visibility == "visible" else "")
    st.html(
        '<style>' + selector + ':has(> [data-testid="stSkeleton"])'
        '{container-type:inline-size;container-name:' + container + ';}'
        + skeleton + '{height:auto;}'
        + label_rule
        + skeleton + '::after{content:"";display:block;height:4.25rem;}'
        # The pinned empty dropzone stacks its button and size hint below 23rem:
        # padding1.5rem + button2.5rem + gap.75rem + hint1.4rem.
        + '@container ' + container + ' (width < 23rem){'
        + skeleton + '::after{height:6.15rem;}}'
        # The 44px compact button still fits within the native 4.25rem
        # horizontal dropzone. Only the narrow, stacked dropzone grows.
        + '@media(max-width:900px),(pointer:coarse){'
        + '@container ' + container + ' (width < 23rem){'
        + skeleton + '::after{height:6.4rem;}}}</style>'
    )
