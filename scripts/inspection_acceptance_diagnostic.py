"""Safety gate for the disposable inspection acceptance diagnostic fixture."""
import os
from pathlib import Path
import tempfile

from scripts.workspace_browser_observations import require_synthetic_root


def require_diagnostic_root(base):
    root = Path(base).resolve()
    if (os.environ.get('EPC_INSPECTION_DIAGNOSTIC') != '1'
            or os.environ.get('EPC_INSPECTION_REVIEW_FIXTURE') != '1'
            or root.parent != Path(tempfile.gettempdir()).resolve()
            or not root.name.startswith('inspection-diagnostic-')):
        raise ValueError('Inspection diagnostics require a dedicated disposable synthetic root.')
    require_synthetic_root(root)
