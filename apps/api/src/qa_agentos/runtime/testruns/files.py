"""Files of a test execution: check them, remove credentials, store them.

A problem with a file never changes the test results. It is recorded with the execution instead.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Mapping, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from qa_agentos.execution_contracts import ArtifactReference, ArtifactType, ExecutionRequest, ExecutionResult
from qa_agentos.models.domain import Artifact, Run
from qa_agentos.runtime.events import queue_run_event, utc_now
from qa_agentos.runtime.pubsub import RunEventPayload
from qa_agentos.runtime.storage import StorageError, get_storage_client
from qa_agentos.runtime.testruns.redaction import clean_text

logger = get_logger(__name__)

MAX_FILES = 200
#: For cleaning and storing all files of an execution.
STORE_SECONDS = 120.0
_TEXT_TYPES = frozenset({ArtifactType.LOG, ArtifactType.JSON, ArtifactType.TEXT})
#: Types that a browser shows without running anything. Everything else is a plain download.
_SAFE_BINARY_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "video/webm", "video/mp4", "application/zip"})


@dataclass(frozen=True)
class StoredFile:
    artifact_id: uuid.UUID
    reference: ArtifactReference  # describes the stored content, not what the runner sent
    content_type: str
    key: str = ""


@dataclass
class ExecutionFiles:
    stored: List[StoredFile] = field(default_factory=list)
    #: Why files are missing: ``{"name", "reason"}``.
    problems: List[Dict[str, str]] = field(default_factory=list)

    def summary(self) -> Dict[str, Any]:
        return {
            "stored": [
                {
                    "artifact_id": str(file.artifact_id),
                    "name": file.reference.name,
                    "case_id": file.reference.case_id,
                    "sensitive": file.reference.sensitive,
                }
                for file in self.stored
            ],
            "problems": self.problems,
        }


def _clean(
    reference: ArtifactReference, data: bytes, request: ExecutionRequest
) -> Optional[Tuple[ArtifactReference, bytes, str]]:
    """The file as it may be stored, or ``None`` if it became too large.

    Files that cannot be searched for credentials are kept as they are and marked sensitive.
    """
    content_type = (
        reference.content_type if reference.content_type in _SAFE_BINARY_TYPES else "application/octet-stream"
    )
    sensitive = True
    if reference.artifact_type in _TEXT_TYPES:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = "\0"
        if "\0" not in text:  # UTF-16 looks like UTF-8 with zeros
            cleaned = clean_text(text, request.credentials)
            if cleaned is None:
                return None
            data, sensitive = cleaned.encode("utf-8"), reference.sensitive
            content_type = "application/json" if reference.artifact_type is ArtifactType.JSON else "text/plain"
    # The checksum of the original would help to guess a removed password.
    stored = reference.model_copy(
        update={"sensitive": sensitive, "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    )
    return stored, data, content_type


async def store_files(
    request: ExecutionRequest,
    result: ExecutionResult,
    received: Mapping[str, bytes],
    project_id: uuid.UUID,
    files: ExecutionFiles,
) -> None:
    """Store the files that the result lists. Fills ``files`` as it goes, so the caller always knows what exists."""
    storage_down = False
    for position, reference in enumerate(result.artifacts):
        data = received.get(reference.name)
        problem = None
        if position >= MAX_FILES:
            problem = "too many files"
        elif data is None:
            problem = "not received"
        elif len(data) != reference.size_bytes or hashlib.sha256(data).hexdigest() != reference.sha256:
            problem = "does not match its size or checksum"
        elif storage_down:
            problem = "could not be stored"
        else:
            cleaned = await asyncio.to_thread(_clean, reference, data, request)
            if cleaned is None:
                problem = "too large after removing credentials"
            else:
                stored, data, content_type = cleaned
                try:
                    await _upload(project_id, request.run_id, data, StoredFile(uuid.uuid4(), stored, content_type), files)
                except StorageError:
                    problem, storage_down = "could not be stored", True
        if problem:
            files.problems.append({"name": reference.name, "reason": problem})
    if files.problems:
        logger.warning(
            "Files of a test execution are missing", run_id=str(request.run_id), problems=files.problems[:10]
        )


async def _upload(
    project_id: uuid.UUID, run_id: uuid.UUID, data: bytes, file: StoredFile, files: ExecutionFiles
) -> None:
    upload = asyncio.ensure_future(
        asyncio.to_thread(
            get_storage_client().upload_artifact_bytes,
            project_id=project_id,
            run_id=run_id,
            name=file.reference.name,
            data=data,
            content_type=file.content_type,
        )
    )
    try:
        await asyncio.shield(upload)
    finally:
        # A thread cannot be cancelled: wait for it, so that an upload in progress can still be deleted.
        key, _, _ = await upload
        files.stored.append(replace(file, key=key))


async def discard_files(files: ExecutionFiles) -> None:
    """Delete stored files that no database row will ever refer to."""
    for file in files.stored:
        try:
            await asyncio.to_thread(get_storage_client().delete_object, file.key)
        except StorageError:
            logger.warning("Could not delete an unused file", key=file.key)
    files.stored.clear()


def record_files(session: AsyncSession, run: Run, files: ExecutionFiles) -> None:
    """Add the artifact rows to the caller's transaction. Their events are published after its commit."""
    for file in files.stored:
        reference = file.reference
        created = utc_now()
        session.add(
            Artifact(
                id=file.artifact_id,
                project_id=run.project_id,
                run_id=run.id,
                name=reference.name,
                artifact_type=reference.artifact_type.value,
                minio_key=file.key,
                content_hash=reference.sha256,
                file_size_bytes=reference.size_bytes,
                content_type=file.content_type,
                sensitive=reference.sensitive,
                created_at=created,
            )
        )
        queue_run_event(
            session,
            RunEventPayload(
                event="artifact.created",
                run_id=str(run.id),
                project_id=str(run.project_id),
                timestamp=created.isoformat(),
                data={
                    "artifact_id": str(file.artifact_id),
                    "name": reference.name,
                    "artifact_type": reference.artifact_type.value,
                    "file_size_bytes": reference.size_bytes,
                },
            ),
        )
