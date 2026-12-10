"""Start Gunicorn in a process whose pid already names a leftover metric file.

A container usually gives the server the same pid on every start, so a file
left by the last run can carry the new master's pid. exec keeps the pid, which
lets a test create exactly that situation.
"""

import os
import sys
from pathlib import Path

directory = Path(os.environ["PROMETHEUS_MULTIPROC_DIR"])
(directory / f"counter_{os.getpid()}.db").write_bytes(b"left over")
os.execv(sys.executable, [sys.executable, "-m", "gunicorn", *sys.argv[1:]])  # noqa: S606
