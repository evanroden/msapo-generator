"""Disposable release contract. No Azure credentials or production adapter here.

A trusted deploy job must bind the inputs to actual GitHub/Azure refs and an
Azure validation receipt, and implement this protocol before activation.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol


@dataclass(frozen=True)
class Receipt:
    sha: str
    run_id: str
    result: str
    mode: str


@dataclass(frozen=True)
class Image:
    reference: str
    stamped_sha: str


class Target(Protocol):
    def tips(self) -> tuple[str, str]: ...  # approved GitHub main, synchronized Azure main
    def build(self, sha: str) -> Image: ...
    def images(self) -> tuple[str, str]: ...  # app, backup job
    def protect_data(self) -> None: ...  # reviewed mounted-share protection, before write
    def set_app(self, digest: str) -> None: ...
    def smoke(self, sha: str) -> bool: ...  # revision health and authenticated build check
    def set_backup(self, digest: str) -> None: ...
    def restore(self, app: str, backup: str) -> None: ...


def release(target: Target, approved: str, checkout: str, receipt: Receipt) -> Image:
    """Exercise only with a disposable adapter; require a full-suite exact receipt."""
    if not re.fullmatch(r"[0-9a-f]{40}", approved) or checkout != approved:
        raise ValueError("Wrong checkout SHA")
    if receipt.sha != approved or not receipt.run_id or receipt.result != "Succeeded" or receipt.mode != "full":
        raise ValueError("Missing passing exact-SHA full validation")

    def current() -> None:
        if target.tips() != (approved, approved):
            raise ValueError("Stale or divergent repository tips")

    current()
    image = target.build(approved)
    if image.stamped_sha != approved or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image.reference):
        raise ValueError("Image must have an immutable digest and exact commit stamp")
    current()
    old_app, old_backup = target.images()
    target.protect_data()
    current()
    try:
        target.set_app(image.reference)
        if not target.smoke(approved):
            raise RuntimeError("App health or authenticated exact-build smoke failed")
        current()
        target.set_backup(image.reference)
        if target.images() != (image.reference, image.reference):
            raise RuntimeError("App/backup digest mismatch")
    except Exception:
        target.restore(old_app, old_backup)
        if target.images() != (old_app, old_backup):
            raise RuntimeError("Rollback image verification failed")
        raise
    return image
