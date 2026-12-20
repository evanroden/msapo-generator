"""The immutable image starts real Streamlit sessions without file watching."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PROBE = r"""
import asyncio
import json
from unittest.mock import Mock, patch
from click.testing import CliRunner
from streamlit import config
from streamlit.runtime.app_session import AppSession
from streamlit.runtime.script_data import ScriptData
from streamlit.runtime.scriptrunner.script_cache import ScriptCache
from streamlit.web import cli

observed = {}
def probe(path, is_hello, args, flag_options):
    async def inspect():
        # Exercise the actual AppSession constructor after the real CLI has
        # loaded its environment. Do not start background filesystem watchers.
        with patch.object(AppSession, 'register_file_watchers') as register:
            session = AppSession(ScriptData(path), Mock(), ScriptCache(), None, {})
            observed.update(mode=config.get_option('server.fileWatcherType'),
                            registered=register.called,
                            watcher_present=session._local_sources_watcher is not None)
            session.shutdown()
    asyncio.run(inspect())

with patch('streamlit.web.bootstrap.run', probe):
    result = CliRunner().invoke(cli.main, ['run', 'run_web.py', '--server.headless=true'])
    if result.exit_code:
        raise RuntimeError(result.output) from result.exception
print(json.dumps(observed))
"""


def _session_for(mode):
    env = dict(os.environ, STREAMLIT_SERVER_FILE_WATCHER_TYPE=mode)
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env,
                            text=True, capture_output=True, timeout=30, check=True)
    return json.loads(result.stdout)


def test_image_setting_disables_session_file_watcher_with_development_control():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    setting = re.search(r"(?m)^ENV STREAMLIT_SERVER_FILE_WATCHER_TYPE=(\w+)$", dockerfile)
    assert setting and setting.group(1) == "none"
    assert _session_for(setting.group(1)) == {
        "mode": "none", "registered": False, "watcher_present": False,
    }
    # Outside the immutable image an explicitly enabled development watcher
    # still follows Streamlit's ordinary registration path.
    assert _session_for("auto") == {
        "mode": "auto", "registered": True, "watcher_present": False,
    }
