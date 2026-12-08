"""Cache advice must not change verified, atomic object publication."""
import hashlib
import os

import pytest

from app import monthly_report_library as library
from app.monthly_report_objects import store_file


@pytest.mark.parametrize('mode', ['unavailable', 'source_changed'])
def test_large_source_cache_hint_keeps_atomic_integrity(tmp_path, monkeypatch, mode):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original = b'Synthetic report bytes.' * (1500000)
    assert len(original) > 32 * 1024 * 1024
    digest = hashlib.sha256(original).hexdigest()
    source = tmp_path / 'synthetic.docx'
    source.write_bytes(original)
    destination = tmp_path / 'monthly_reports' / 'library' / 'synthetic' / 'site' / 'imports' / (digest + '.docx')
    calls = []

    def advise(fd, offset, length, advice):
        calls.append((offset, length))
        if mode == 'unavailable':
            raise OSError('synthetic unsupported filesystem')
        if len(calls) == 1:
            with source.open('r+b') as stream:
                stream.write(b'X')

    monkeypatch.setattr(os, 'posix_fadvise', advise, raising=False)
    monkeypatch.setattr(os, 'POSIX_FADV_DONTNEED', 4, raising=False)
    if mode == 'source_changed':
        with pytest.raises(library.LibraryError, match='does not match'):
            store_file(destination, source)
        assert not destination.exists()
        assert not list((tmp_path / 'monthly_reports').rglob('.pending-*'))
    else:
        store_file(destination, source)
        assert source.read_bytes() == destination.read_bytes() == original
    assert calls
