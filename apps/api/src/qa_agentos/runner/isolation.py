"""Linux process settings that keep jobs apart from the runner service and from each other."""

from __future__ import annotations

import ctypes
import os
import resource
import signal
from typing import Set

#: Memory of one job process. All jobs, /work and the service together must fit into the container's limit
#: (deploy/docker-compose.yml), so that a job which needs more fails alone.
JOB_MEMORY_BYTES = 192 * 1024 * 1024

_PR_SET_PDEATHSIG = 1
_PR_SET_DUMPABLE = 4
_PR_SET_CHILD_SUBREAPER = 36


def _prctl(option: int, value: int) -> None:
    if ctypes.CDLL(None, use_errno=True).prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl failed")


def hide_memory() -> None:
    """Other processes of the same user can no longer read this one's memory and environment."""
    _prctl(_PR_SET_DUMPABLE, 0)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def adopt_orphans() -> None:
    """Processes that a job leaves behind become children of this one, so it can find and end them."""
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)


def children() -> Set[int]:
    """Direct children of this process, including ended ones that nobody has waited for."""
    found = set()
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/stat") as file:
                    parent = int(file.read().rpartition(")")[2].split()[1])
            except (FileNotFoundError, ProcessLookupError):
                continue
            if parent == os.getpid():
                found.add(int(entry))
    return found


def confine_job() -> None:
    """For a job process: die with the runner service, use limited memory, and be the first to go if the
    container's memory runs out all the same."""
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    with open("/proc/self/oom_score_adj", "w") as file:
        file.write("800")
    resource.setrlimit(resource.RLIMIT_DATA, (JOB_MEMORY_BYTES, JOB_MEMORY_BYTES))
    hide_memory()
