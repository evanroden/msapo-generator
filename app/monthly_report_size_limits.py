"""Size caps that a deployment can raise by environment setting.

Azure can set higher values than the Render test host. A missing, malformed or
non-positive setting falls back to the default.
"""
from __future__ import annotations

import os

MB = 1024 * 1024


def limit_bytes(name: str, default_mb: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(float(raw) * MB) if raw else 0
    except (ValueError, OverflowError):
        value = 0
    return value if value > 0 else default_mb * MB


# One shared ceiling for prepared report page images. Render keeps 60 MiB; Azure raises it
# with MSAPO_MAX_PREPARED_IMAGES_MB (Evan: bigger caps go on Azure, never a Render upgrade).
MAX_PREPARED_IMAGES_BYTES = limit_bytes("MSAPO_MAX_PREPARED_IMAGES_MB", 60)
MAX_PREPARED_IMAGES_MB = MAX_PREPARED_IMAGES_BYTES // MB
