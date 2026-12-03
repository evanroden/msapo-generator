import os
import subprocess
import sys


def test_library_and_directory_caps_follow_environment():
    # A fresh interpreter, so no module is reloaded inside the shared test process.
    code = ("import app.monthly_report_library as l, app.monthly_report_directory as d;"
            "print(l.MAX_ASSET_BYTES, d.MAX_UPLOAD_BYTES)")
    base = {k: v for k, v in os.environ.items() if not k.startswith("MSAPO_MAX_")}
    out = subprocess.run([sys.executable, "-c", code], env=base, capture_output=True, text=True, check=True).stdout.split()
    assert out == [str(30 * 1024 * 1024), str(30 * 1024 * 1024)]
    env = dict(base, MSAPO_MAX_LIBRARY_ASSET_MB="64", MSAPO_MAX_DIRECTORY_UPLOAD_MB="60")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == [str(64 * 1024 * 1024), str(60 * 1024 * 1024)]
