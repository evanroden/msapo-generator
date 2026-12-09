"""Synthetic checks for memory-bounded Streamlit upload value isolation."""
from concurrent.futures import ThreadPoolExecutor
import copy
import tracemalloc

import pytest
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec


def _prepare_starting_picker():
    from app.monthly_report_upload_guidance import starting_upload_options

    assert starting_upload_options()["max_upload_size"] > 0


@pytest.fixture
def application(monkeypatch):
    # Begin with the standard deepcopy behavior. Remove our registration after
    # the test so unrelated tests and any pre-existing handler remain intact.
    monkeypatch.delitem(copy._deepcopy_dispatch, UploadedFile, raising=False)
    _prepare_starting_picker()
    yield
    copy._deepcopy_dispatch.pop(UploadedFile, None)


def _upload(data):
    urls = FileURLs(file_id="invented-id", upload_url="/synthetic/upload",
                    delete_url="/synthetic/delete")
    return UploadedFile(UploadedFileRec("invented-id", "synthetic.docx",
                                        "application/octet-stream", data), urls)


def test_starting_report_widget_copy_does_not_duplicate_the_full_upload(application):
    original = _upload(b"s" * (32 * 1024 * 1024))
    original.seek(117)
    tracemalloc.start()
    try:
        copied = copy.deepcopy(original)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, f"copy allocated {peak} bytes"
    assert copied.tell() == original.tell() == 117
    assert copied.size == original.size


def test_copied_uploads_keep_independent_data_metadata_and_cursors(application):
    original = _upload(b"A" * 100_000)
    original.seek(10)
    original.extra = {"self": original, "tags": ["synthetic"]}
    copied = copy.deepcopy(original)
    assert copied.extra["self"] is copied
    assert copied._file_urls is not original._file_urls
    copied._file_urls.upload_url = "/synthetic/other"
    copied.extra["tags"].append("changed")
    copied.seek(0)
    copied.write(b"B")
    assert original.tell() == 10
    assert original.getvalue() == b"A" * 100_000
    assert original._file_urls.upload_url == "/synthetic/upload"
    assert original.extra["tags"] == ["synthetic"]
    original.seek(1)
    original.write(b"C")
    assert copied.getvalue()[:2] == b"BA"
    assert original.getvalue()[:2] == b"AC"


def test_parallel_copies_do_not_share_mutable_upload_content(application):
    original = _upload(b"Q" * 100_000)
    original.seek(9)

    def worker(number):
        clone = copy.deepcopy(original)
        clone.seek(0)
        clone.write(bytes([number]))
        return clone.getvalue()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(1, 9)))
    assert original.getvalue() == b"Q" * 100_000
    assert original.tell() == 9
    assert [data[0] for data in results] == list(range(1, 9))
    assert all(data[1:] == b"Q" * 99_999 for data in results)


def test_large_standard_upload_copies_are_independent_across_threads(application):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    original.seek(9)

    def worker(number):
        clone = copy.deepcopy(original)
        clone.seek(0)
        clone.write(bytes([number]))
        return clone

    with ThreadPoolExecutor(max_workers=4) as pool:
        copies = list(pool.map(worker, range(1, 5)))
    assert original.tell() == 9
    assert original.getvalue()[0] == ord("Q")
    assert [clone.getvalue()[0] for clone in copies] == list(range(1, 5))
    assert len({id(clone._file_urls) for clone in copies}) == len(copies)


def test_large_copy_keeps_exported_buffers_and_later_writes_independent(application):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    original.seek(17 * 1024 * 1024 + 3)
    copied = copy.deepcopy(original)
    assert copied.tell() == original.tell()
    view = copied.getbuffer()
    try:
        view[0] = ord("B")
        assert original.getvalue()[0] == ord("Q")
    finally:
        view.release()
    original.seek(1)
    original.write(b"C")
    assert copied.getvalue()[:2] == b"BQ"
    assert original.getvalue()[:2] == b"QC"


def test_copy_snapshots_a_source_with_an_exported_mutable_buffer(application):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    original.seek(8)
    view = original.getbuffer()
    try:
        copied = copy.deepcopy(original)
        view[0] = ord("B")
        assert copied.tell() == 8
        assert copied.getvalue()[0] == ord("Q")
        copied.seek(1)
        copied.write(b"C")
        assert view[1] == ord("Q")
    finally:
        view.release()


def test_large_upload_with_extra_metadata_keeps_default_copy_semantics(application):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    original.extra = {"self": original, "tags": ["synthetic"]}
    copied = copy.deepcopy(original)
    assert copied.extra["self"] is copied
    copied.extra["tags"].append("changed")
    copied.write(b"B")
    assert original.extra["tags"] == ["synthetic"]
    assert original.getvalue()[0] == ord("Q")


def test_mismatched_declared_size_is_not_silently_rewritten(application):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    original.size -= 1
    copied = copy.deepcopy(original)
    assert copied.size == original.size
    assert len(copied.getvalue()) == 17 * 1024 * 1024
    copied.write(b"B")
    assert original.getvalue()[0] == ord("Q")


def test_closed_upload_still_rejects_deepcopy(application):
    original = _upload(b"synthetic")
    original.close()
    with pytest.raises(ValueError, match="closed"):
        copy.deepcopy(original)


def test_upload_subclass_keeps_its_independent_default_copy(application):
    class DerivedUpload(UploadedFile):
        pass

    urls = FileURLs(file_id="invented-id")
    original = DerivedUpload(UploadedFileRec("invented-id", "synthetic.docx",
                                             "application/octet-stream", b"synthetic"), urls)
    copied = copy.deepcopy(original)
    copied.seek(0)
    copied.write(b"S")
    assert type(copied) is DerivedUpload
    assert copied.getvalue() == b"Synthetic"
    assert original.getvalue() == b"synthetic"


def test_application_does_not_replace_an_existing_copy_handler(monkeypatch):
    def prior_handler(value, memo):
        return object()

    monkeypatch.setitem(copy._deepcopy_dispatch, UploadedFile, prior_handler)
    _prepare_starting_picker()
    assert copy._deepcopy_dispatch[UploadedFile] is prior_handler


def test_changed_streamlit_copy_protocol_keeps_default_behavior(monkeypatch):
    monkeypatch.delitem(copy._deepcopy_dispatch, UploadedFile, raising=False)
    missing = object()
    previous = UploadedFile.__dict__.get("__getstate__", missing)
    try:
        UploadedFile.__getstate__ = lambda self: None
        _prepare_starting_picker()
        assert UploadedFile not in copy._deepcopy_dispatch
    finally:
        if previous is missing:
            del UploadedFile.__getstate__
        else:
            UploadedFile.__getstate__ = previous


def test_copy_protocol_added_after_startup_is_still_honored(application):
    missing = object()
    previous = UploadedFile.__dict__.get("__deepcopy__", missing)
    marker = object()
    try:
        UploadedFile.__deepcopy__ = lambda self, memo: marker
        assert copy.deepcopy(_upload(b"Q" * (17 * 1024 * 1024))) is marker
    finally:
        if previous is missing:
            del UploadedFile.__deepcopy__
        else:
            UploadedFile.__deepcopy__ = previous


def test_missing_streamlit_metadata_type_keeps_standard_copy(application, monkeypatch):
    from app import monthly_report_upload_copy

    original = _upload(b"Q" * (17 * 1024 * 1024))
    monkeypatch.setattr(monthly_report_upload_copy, "FileURLs", None)
    copied = copy.deepcopy(original)
    copied.write(b"B")
    assert original.getvalue()[0] == ord("Q")
    assert copied.getvalue()[0] == ord("B")


def test_reducer_added_after_startup_keeps_standard_copy_semantics(application):
    missing = object()
    previous = UploadedFile.__dict__.get("__reduce_ex__", missing)
    original = _upload(b"Q" * (17 * 1024 * 1024))
    try:
        # A reducer may name a global singleton; deepcopy then returns the
        # original object instead of trying to reconstruct it.
        UploadedFile.__reduce_ex__ = lambda self, protocol: "synthetic_global"
        assert copy.deepcopy(original) is original
    finally:
        if previous is missing:
            del UploadedFile.__reduce_ex__
        else:
            UploadedFile.__reduce_ex__ = previous


def test_registered_reducer_added_after_startup_is_not_ignored(application, monkeypatch):
    original = _upload(b"Q" * (17 * 1024 * 1024))
    monkeypatch.setitem(copy.dispatch_table, UploadedFile, lambda value: "synthetic_global")
    assert copy.deepcopy(original) is original
