"""Keep large, immutable Word uploads cheap to copy between widget states.

Streamlit returns a deep copy of every uploader value on each rerun. Its
uploaded-file object is a BytesIO, whose default deepcopy duplicates the entire
buffer even when neither copy writes to it. For the exact, ordinary Streamlit
type on CPython, an immutable BytesIO snapshot can be shared until either copy
is changed. All other values use the standard deepcopy implementation.
"""
from __future__ import annotations

import copy
import io
import sys

try:
    from streamlit.proto.Common_pb2 import FileURLs
    from streamlit.runtime.uploaded_file_manager import UploadedFile
except (ImportError, AttributeError):
    # A different Streamlit version may not expose these internals. The app
    # must continue with Python's ordinary deepcopy behavior in that case.
    FileURLs = None
    UploadedFile = None


_LARGE_UPLOAD_BYTES = 16 * 1024 * 1024
_FIELDS = frozenset({"file_id", "name", "type", "size", "_file_urls"})


def _standard_copy(value, memo):
    """Take Python's ordinary BytesIO reconstruction path unchanged."""
    method = getattr(value, "__deepcopy__", None)
    if method is not None:
        return method(memo)
    reducer = copy.dispatch_table.get(type(value))
    if reducer:
        state = reducer(value)
    else:
        reducer = getattr(value, "__reduce_ex__", None)
        if reducer is not None:
            state = reducer(4)
        else:
            reducer = getattr(value, "__reduce__", None)
            if not reducer:
                raise copy.Error("un(deep)copyable object of type %s" % type(value))
            state = reducer()
    if isinstance(state, str):
        return value
    return copy._reconstruct(value, memo, *state)


def _expected_protocol():
    if (UploadedFile is None or FileURLs is None
            or UploadedFile.__bases__ != (io.BytesIO,)
            or getattr(UploadedFile, "__deepcopy__", None) is not None
            or copy.dispatch_table.get(UploadedFile)):
        return False
    return all(getattr(UploadedFile, name, None) is getattr(io.BytesIO, name, None)
               for name in ("__getattribute__", "__setattr__", "__delattr__", "__getstate__",
                            "__setstate__", "__reduce__", "__reduce_ex__", "__new__"))


def _ordinary_large_word_metadata(attributes):
    return (
        type(attributes) is dict
        and attributes.keys() == _FIELDS
        and all(type(attributes[name]) is str for name in ("file_id", "name", "type"))
        and attributes["name"].casefold().endswith(".docx")
        and type(attributes["size"]) is int
        and attributes["size"] >= _LARGE_UPLOAD_BYTES
        and type(attributes["_file_urls"]) is FileURLs
    )


def _copy_uploaded_file(value, memo):
    # Avoid even inspecting the bytes of unrelated, small, or extended upload
    # objects. In those cases use exactly the same path deepcopy used before.
    if not _expected_protocol():
        return _standard_copy(value, memo)
    attributes = value.__dict__
    if (type(attributes) is not dict
            or not _ordinary_large_word_metadata(attributes.copy())):
        return _standard_copy(value, memo)

    # BytesIO obtains bytes, cursor and attributes together in one C call.
    # The returned bytes are immutable; constructing another BytesIO from
    # them retains copy-on-write isolation for subsequent reads and writes.
    data, position, attributes = io.BytesIO.__getstate__(value)
    if (type(data) is not bytes or type(position) is not int
            or not _ordinary_large_word_metadata(attributes)
            or len(data) != attributes["size"]):
        return _standard_copy(value, memo)

    result = UploadedFile.__new__(UploadedFile)
    io.BytesIO.__init__(result, data)
    result.seek(position)
    memo[id(value)] = result
    result.__dict__.update(copy.deepcopy(attributes, memo))
    return result


def install_bounded_upload_copy():
    """Install only when Streamlit and Python expose the expected semantics.

    Dispatch is keyed by the exact class, so subclasses keep their usual copy
    behavior. An existing handler or a changed Streamlit class always wins.
    Registration is atomic and repeated app reruns are harmless.
    """
    dispatch = getattr(copy, "_deepcopy_dispatch", None)
    if (sys.implementation.name != "cpython" or type(dispatch) is not dict
            or not callable(getattr(copy, "_reconstruct", None))
            or not _expected_protocol()):
        return False
    return dispatch.setdefault(UploadedFile, _copy_uploaded_file) is _copy_uploaded_file
