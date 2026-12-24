"""Reap a foreground CLI even if the application dies without running finally.

This file runs under Python -I -S as the leader of a new POSIX process group.
Normal cancellation is handled by the application, which signals that entire
group. This helper exists for abrupt daemon death (including SIGKILL).
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    parent = int(sys.argv[1])
    group = os.getpid()
    home = Path.cwd().parent
    if (
        os.getpgrp() != group
        or not home.name.startswith("astra-cli-")
        or not home.samefile(os.environ["HOME"])
    ):
        return 125
    if os.getppid() != parent:
        return 125

    child = subprocess.Popen(sys.argv[2:])
    while os.getppid() == parent:
        try:
            code = child.wait(timeout=0.2)
            if os.getppid() == parent:
                return code if code >= 0 else 128 - code
        except subprocess.TimeoutExpired:
            pass

    # Never signal a caller-supplied PID. Only our dedicated group is ours.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.killpg(group, signal.SIGTERM)
    until = time.monotonic() + 0.5
    while time.monotonic() < until and child.poll() is None:
        time.sleep(0.02)
    if child.poll() is None:
        child.kill()
        child.wait()
    # The directory is created 0700 by the adapter. A replaced path must not
    # be followed when a crashed app leaves a stale process behind.
    try:
        if home.samefile(".."):
            shutil.rmtree(home, ignore_errors=True)
    finally:
        os.killpg(group, signal.SIGKILL)
    return 125


if __name__ == "__main__":
    sys.exit(main())
