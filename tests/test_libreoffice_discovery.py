"""Office-binary discovery skips unreadable PATH entries, honestly.

A PATH entry inside a directory the test process cannot read used to crash
the collection probe (PermissionError) or, once guarded, hide every later
accessible candidate behind the first unreadable one. Discovery must try each
PATH entry and count only the ones it can actually read, and it must describe
the real environment even when a fixture has redirected ``shutil.which`` to a
synthetic binary.
"""
import os
import shutil

import conftest
import pytest


@pytest.fixture(autouse=True)
def restore_locked_directory(tmp_path):
    """Let pytest reclaim the intentionally unreadable synthetic PATH entry."""
    yield
    try:
        (tmp_path / 'locked').chmod(0o700)
    except FileNotFoundError:
        pass


def _path_pair(monkeypatch, tmp_path):
    locked = tmp_path / 'locked'
    locked.mkdir()
    (locked / 'libreoffice').write_text('#!/bin/sh\n')
    good = tmp_path / 'good' / 'bin'
    good.mkdir(parents=True)
    soffice = good / 'soffice'
    soffice.write_text('#!/bin/sh\n')
    soffice.chmod(0o755)
    registry = tmp_path / 'good' / 'share' / 'registry'
    registry.mkdir(parents=True)
    (registry / 'writer.xcd').write_text('x')
    (registry / 'calc.xcd').write_text('x')
    locked.chmod(0o000)
    monkeypatch.setenv('PATH', os.pathsep.join((str(locked), str(good))))
    return locked, soffice


def test_unreadable_first_entry_falls_back_to_accessible_alternate(monkeypatch, tmp_path):
    _, soffice = _path_pair(monkeypatch, tmp_path)
    assert conftest.accessible_office_executable() == str(soffice)
    assert conftest.libreoffice_can_convert() is True


def test_no_accessible_candidate_means_cannot_convert(monkeypatch, tmp_path):
    locked = tmp_path / 'locked'
    locked.mkdir()
    (locked / 'libreoffice').write_text('#!/bin/sh\n')
    locked.chmod(0o000)
    monkeypatch.setenv('PATH', str(locked))
    assert conftest.accessible_office_executable() is None
    assert conftest.libreoffice_can_convert() is False


def test_discovery_ignores_a_redirected_which(monkeypatch, tmp_path):
    """A fixture's synthetic ``shutil.which`` must not fool the probe."""
    _, soffice = _path_pair(monkeypatch, tmp_path)
    synthetic = tmp_path / 'synthetic-calc'
    synthetic.write_text('#!/bin/sh\n')
    synthetic.chmod(0o755)
    monkeypatch.setattr(shutil, 'which', lambda name: str(synthetic))
    assert conftest.accessible_office_executable() == str(soffice)
    assert conftest.libreoffice_can_convert() is True


def test_resolve_denied_first_candidate_selects_exact_later_executable(monkeypatch, tmp_path):
    """A candidate whose resolve is denied loses to the exact later real one.

    Monkeypatched rather than permission-based so the regression is
    deterministic even when the suite runs as root.
    """
    from pathlib import Path

    denied_dir = tmp_path / 'denied' / 'bin'
    denied_dir.mkdir(parents=True)
    denied = denied_dir / 'libreoffice'
    denied.write_text('#!/bin/sh\n')
    denied.chmod(0o755)
    good_dir = tmp_path / 'good' / 'bin'
    good_dir.mkdir(parents=True)
    real = good_dir / 'libreoffice'
    real.write_text('#!/bin/sh\n')
    real.chmod(0o755)
    registry = tmp_path / 'good' / 'share' / 'registry'
    registry.mkdir(parents=True)
    (registry / 'writer.xcd').write_text('x')
    (registry / 'calc.xcd').write_text('x')
    monkeypatch.setenv('PATH', os.pathsep.join((str(denied_dir), str(good_dir))))

    original = Path.resolve

    def guarded(self, *args, **kwargs):
        if self == denied:
            raise PermissionError(13, 'Permission denied', str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', guarded)
    assert conftest.libreoffice_can_convert() is True
    assert conftest.accessible_office_executable() == str(real)
