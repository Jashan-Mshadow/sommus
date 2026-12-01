"""A safety net for the always-on Mac processes: log their memory, and restart one that has grown far past normal.

`sommus live` once leaked 22 KB per microphone chunk and reached 19 GB in 7 hours on the 8 GB Air, which pushed the
whole Mac into 9 GB of swap and filled its disk (2026-12-01). The cause is fixed (voice.SpeechDetector), but any
future leak should cost a 10-second restart, not the Mac. The wrapper script starts it again 5 s after it exits.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

CHECK_SECONDS = 60
LOG_EVERY = 10  # checks: one log line every 10 minutes


class _RUsage(ctypes.Structure):  # rusage_info_v2: a uuid, then 64-bit counters; the 8th is the phys footprint
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(f"f{i}", ctypes.c_uint64) for i in range(20)]


def footprint_mb(pid: int | None = None) -> float:
    """What Activity Monitor calls Memory for a process: what it holds in RAM, compressed or swapped."""
    info = _RUsage()
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    if libc.proc_pid_rusage(pid or os.getpid(), 2, ctypes.byref(info)) != 0:
        return 0.0
    return info.f7 / 1e6


def over_limit(mb: float, limit_mb: float, busy: bool) -> bool:
    """Restart only when past the limit and not mid-conversation: a cut-off reply is worse than waiting a minute."""
    return limit_mb > 0 and mb > limit_mb and not busy


class MemoryGuard:
    def __init__(self, log_file: Path, limit_mb: float, busy: Callable[[], bool], name: str = "sommus live"):
        self.log_file = log_file
        self.limit_mb = limit_mb
        self.busy = busy
        self.name = name

    def start(self) -> None:
        threading.Thread(target=self._run, name="sommus-memory-guard", daemon=True).start()

    def _log(self, mb: float, event: str) -> None:
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "process": self.name, "mb": round(mb), "event": event}
        try:
            with self.log_file.open("a") as f:
                f.write(json.dumps(line) + "\n")
        except OSError:
            pass

    def _run(self) -> None:
        checks = 0
        while True:
            time.sleep(CHECK_SECONDS)
            mb = footprint_mb()
            if checks % LOG_EVERY == 0:
                self._log(mb, "check")
            checks += 1
            if over_limit(mb, self.limit_mb, self.busy()):
                self._log(mb, "restart")
                sys.stderr.write(f"{self.name} is using {mb:.0f} MB (limit {self.limit_mb:.0f}): restarting it.\n")
                os._exit(0)  # the wrapper script starts a fresh one in 5 s
