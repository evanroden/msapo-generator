"""Read a Linux process's own post-exec resident-memory high-water mark."""
from pathlib import Path
import sys


def linux_peak_rss_kib():
    """Return VmHWM in KiB, failing if the kernel does not report it.

    getrusage(RUSAGE_SELF).ru_maxrss can include the parent's earlier peak
    after fork/exec, even though those pages are not resident in this process.
    VmHWM is attached to the current executable's memory map instead.
    """
    if not sys.platform.startswith("linux"):
        raise RuntimeError("A Linux process status file is required.")
    try:
        lines = Path("/proc/self/status").read_text(encoding="ascii").splitlines()
        matches = [line.split() for line in lines if line.startswith("VmHWM:")]
        if (len(matches) != 1 or len(matches[0]) != 3 or matches[0][2] != "kB"
                or not matches[0][1].isdigit() or int(matches[0][1]) < 1):
            raise ValueError("Missing or invalid VmHWM")
        return int(matches[0][1])
    except (OSError, UnicodeError, ValueError) as exc:
        raise RuntimeError("The current process memory high-water mark is unavailable.") from exc
