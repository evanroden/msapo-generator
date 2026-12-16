"""Flush a native grid's pending edit before its button action is sent.

Streamlit 1.61.1 debounces cell updates for 150 ms, but sends ButtonColumn
actions immediately. A fast action can otherwise rebase the grid before its
preceding edit arrives. Use the grid's own flush, preserving native batching.
"""
from hashlib import sha256

DATAFRAME_BUNDLE = "DataFrame.v-5GXvjU.js"
DATAFRAME_SHA256 = "9e7ad369664508a9614cc23408b3e93f47489263ee4ef39f4ff0849535efc2e3"
BOUNDARIES = (
    (b"function Oh({element:e,widgetMgr:t,fragmentId:n,columns:r,getCellContent:i,getOriginalIndex:a,theme:o,disabled:s})",
     b"function Oh({element:e,widgetMgr:t,fragmentId:n,columns:r,getCellContent:i,getOriginalIndex:a,theme:o,disabled:s,flushEditState:x})"),
    (b"let c=JSON.stringify({row:i,label:a});t.setStringTriggerValue({id:o,formId:e.formId},c,{fromUi:!0},n)},[f,s,t,e.buttonClickWidgets,e.formId,n]),h=",
     b"let c=JSON.stringify({row:i,label:a});x?.(),t.setStringTriggerValue({id:o,formId:e.formId},c,{fromUi:!0},n)},[f,s,t,e.buttonClickWidgets,e.formId,n,x]),h="),
    (b"Oh({element:e,widgetMgr:i,fragmentId:c,columns:lt,getCellContent:gt,getOriginalIndex:dt,theme:N.glideTheme,disabled:r})",
     b"Oh({element:e,widgetMgr:i,fragmentId:c,columns:lt,getCellContent:gt,getOriginalIndex:dt,theme:N.glideTheme,disabled:r,flushEditState:qe})"),
)


def repair_dataframe_edit_flush(raw):
    """Change only the known native hook and caller in the locked bundle."""
    if sha256(raw).hexdigest() != DATAFRAME_SHA256 or any(raw.count(old) != 1 for old, _ in BOUNDARIES):
        raise RuntimeError("Unexpected locked DataFrame edit-flush boundary; no bytes were changed.")
    for old, new in BOUNDARIES:
        raw = raw.replace(old, new, 1)
    return raw
