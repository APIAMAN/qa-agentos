"""The files of a job: written by the engine, read by the service once the job's processes are gone."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import BinaryIO, Iterator, List, Optional, Tuple

from qa_agentos.execution_contracts import ArtifactReference, ArtifactType, ExecutionLimits

FOLDER = "artifacts"
#: All jobs share /work, which is kept in memory (64 MB for 4 jobs, see deploy/docker-compose.yml).
MAX_JOB_BYTES = 12 * 1024 * 1024
MAX_FILES = 200


class JobFiles:
    """Engines add their evidence here."""

    def __init__(self, folder: Path, limits: ExecutionLimits) -> None:
        self._folder = folder / FOLDER
        self._folder.mkdir()
        self._max_file = limits.max_artifact_bytes
        self._left = min(MAX_JOB_BYTES, limits.max_total_artifact_bytes)
        self.references: List[ArtifactReference] = []

    def add(
        self,
        name: str,
        artifact_type: ArtifactType,
        content_type: str,
        data: bytes,
        *,
        case_id: Optional[str] = None,
        sensitive: bool = False,
    ) -> bool:
        """Keep a file. ``False`` if it does not fit into the job's limits; the tests go on without it.

        The worker removes the credentials it knows from text. Set ``sensitive`` if the file may hold
        anything else that should not be shown.
        """
        reference = ArtifactReference(
            name=name,
            artifact_type=artifact_type,
            content_type=content_type,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            sensitive=sensitive,
            case_id=case_id,
        )
        if any(name == other.name for other in self.references):
            raise ValueError("file names must be unique")
        if len(data) > min(self._max_file, self._left) or len(self.references) >= MAX_FILES:
            return False
        (self._folder / name).write_bytes(data)
        self._left -= len(data)
        self.references.append(reference)
        return True


def open_files(folder: str) -> Iterator[Tuple[str, int, BinaryIO]]:
    """Name, size and content of the job's files, within the limits. The caller closes the files.

    The job may have put anything here. Links are never followed: one could point to the environment of
    the service, which has the token.
    """
    try:
        directory = os.open(os.path.join(folder, FOLDER), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        left = MAX_JOB_BYTES
        for name in sorted(os.listdir(directory))[:MAX_FILES]:
            try:
                # Without O_NONBLOCK, opening a pipe would wait forever.
                file = os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb")
            except OSError:
                continue
            found = os.fstat(file.fileno())
            if stat.S_ISREG(found.st_mode) and found.st_size <= left and name.isascii() and name.isprintable():
                left -= found.st_size
                yield name, found.st_size, file
            else:
                file.close()
    finally:
        os.close(directory)
