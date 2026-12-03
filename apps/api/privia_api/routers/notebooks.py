"""Notebooks: sources you add, answers grounded in them, documents made from them.

Every answer comes only from the notebook's own sources, with citations that
point at stored passages. Web pages and files on disk need the same
permissions the assistant's tools need. Notebook chat never runs tools.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any, Literal

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from privia_notebook import GENERATORS, artifact_markdown
from privia_shared.errors import BadRequestError, PayloadTooLargeError, PriviaError
from privia_shared.notebook import ARTIFACT_KINDS

from ..deps import ContainerDep

router = APIRouter(prefix="/api/v1/notebooks", tags=["notebooks"])

#: Permission checks for web pages and files are made against this session,
#: the same way the tools are checked against a conversation's session.
NOTEBOOK_SESSION = "notebook"


class NotebookCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2_000)


class NotebookUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2_000)


class SourceCreate(BaseModel):
    kind: Literal["text", "url", "path"]
    title: str = Field(default="", max_length=200)
    text: str | None = Field(default=None, max_length=2_000_000)
    url: str | None = Field(default=None, max_length=2_048)
    path: str | None = Field(default=None, max_length=4_096)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2_000)


class DocumentRequest(BaseModel):
    kind: str = Field(min_length=1, max_length=32)
    source_ids: list[str] = Field(default_factory=list, max_length=50)


def _dump(value: Any) -> Any:
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value.model_dump(mode="json")


@router.get("", summary="Your notebooks")
async def list_notebooks(container: ContainerDep) -> dict[str, Any]:
    return {
        "notebooks": _dump(container.repositories.notebooks.list()),
        "document_types": [
            {
                "kind": g.kind,
                "title": g.title,
                "works_offline": g.works_offline,
                "min_sources": g.min_sources,
            }
            for g in GENERATORS.values()
        ],
    }


@router.post("", summary="Create a notebook")
async def create_notebook(body: NotebookCreate, container: ContainerDep) -> dict[str, Any]:
    notebook = container.repositories.notebooks.create(body.title.strip(), body.description)
    return _dump(notebook)


@router.get("/{notebook_id}", summary="One notebook, its sources, chat and documents")
async def get_notebook(notebook_id: str, container: ContainerDep) -> dict[str, Any]:
    repo = container.repositories.notebooks
    return {
        "notebook": _dump(repo.get(notebook_id)),
        "sources": _dump(repo.sources(notebook_id)),
        "messages": _dump(repo.messages(notebook_id)),
        "documents": _dump(repo.artifacts(notebook_id)),
    }


@router.patch("/{notebook_id}", summary="Rename a notebook")
async def update_notebook(
    notebook_id: str, body: NotebookUpdate, container: ContainerDep
) -> dict[str, Any]:
    notebook = container.repositories.notebooks.update(
        notebook_id,
        title=body.title.strip() if body.title else None,
        description=body.description,
    )
    return _dump(notebook)


@router.delete("/{notebook_id}", summary="Delete a notebook and everything in it")
async def delete_notebook(notebook_id: str, container: ContainerDep) -> dict[str, Any]:
    container.notebooks.delete_notebook(notebook_id)
    return {"deleted": notebook_id}


# --- sources --------------------------------------------------------------------


@router.post("/{notebook_id}/sources/upload", summary="Add a file (PDF, DOCX, TXT, MD, HTML)")
async def upload_source(
    notebook_id: str,
    container: ContainerDep,
    file: UploadFile = File(...),
    title: str | None = Form(default=None, max_length=200),
) -> dict[str, Any]:
    limit = container.settings.max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLargeError(f"That file is larger than the {limit:,} byte limit.")
    source = await container.notebooks.add_file(
        notebook_id, file.filename or "upload", data, title=title
    )
    return _dump(source)


@router.post("/{notebook_id}/sources", summary="Add pasted text, a web page or an allowed file")
async def add_source(
    notebook_id: str, body: SourceCreate, container: ContainerDep
) -> dict[str, Any]:
    service = container.notebooks
    if body.kind == "text":
        if not body.text or not body.text.strip():
            raise BadRequestError("Paste some text to add.")
        source = await service.add_text(notebook_id, body.title, body.text)
    elif body.kind == "url":
        if not body.url:
            raise BadRequestError("Enter the address of a web page.")
        source = await service.add_url(notebook_id, body.url.strip(), session_id=NOTEBOOK_SESSION)
    else:
        if not body.path:
            raise BadRequestError("Choose a file from a folder you have allowed.")
        source = await service.add_path(notebook_id, body.path, session_id=NOTEBOOK_SESSION)
    return _dump(source)


@router.get("/{notebook_id}/sources/{source_id}", summary="A source and its passages")
async def get_source(notebook_id: str, source_id: str, container: ContainerDep) -> dict[str, Any]:
    repo = container.repositories.notebooks
    return {
        "source": _dump(repo.source(notebook_id, source_id)),
        "passages": _dump(repo.chunks(notebook_id, source_id, limit=2_000)),
    }


@router.delete("/{notebook_id}/sources/{source_id}", summary="Remove a source")
async def delete_source(
    notebook_id: str, source_id: str, container: ContainerDep
) -> dict[str, Any]:
    container.notebooks.remove_source(notebook_id, source_id)
    return {"deleted": source_id}


# --- chat -----------------------------------------------------------------------


@router.post("/{notebook_id}/ask", summary="Ask a question answered from the sources")
async def ask(notebook_id: str, body: Question, container: ContainerDep) -> dict[str, Any]:
    answer = await container.notebooks.ask(notebook_id, body.question)
    return {
        "message": _dump(answer.message),
        "dropped_citations": answer.dropped_citations,
    }


@router.post("/{notebook_id}/ask/stream", summary="Ask, and stream the answer")
async def ask_stream(
    notebook_id: str, body: Question, container: ContainerDep, request: Request
) -> StreamingResponse:
    """Server-sent events: ``status``, ``token``, then ``done`` with the verified answer.

    Tokens are the model's draft. The ``done`` event carries the answer after
    citation verification, which replaces the draft.
    """
    container.repositories.notebooks.get(notebook_id)

    async def generate() -> AsyncIterator[str]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def run() -> None:
            try:
                answer = await container.notebooks.ask(
                    notebook_id,
                    body.question,
                    on_token=lambda text: queue.put_nowait({"type": "token", "text": text}),
                    on_event=queue.put_nowait,
                )
                queue.put_nowait(
                    {
                        "type": "done",
                        "message": _dump(answer.message),
                        "dropped_citations": answer.dropped_citations,
                    }
                )
            except PriviaError as exc:
                queue.put_nowait({"type": "error", "code": str(exc.code), "message": exc.message})
            except Exception as exc:
                container.logger.error("notebook.ask_failed", error=type(exc).__name__)
                queue.put_nowait(
                    {
                        "type": "error",
                        "code": "INTERNAL_ERROR",
                        "message": "The answer stopped unexpectedly.",
                    }
                )
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(run())
        yield _sse({"type": "status", "phase": "retrieve", "message": "Searching the sources"})
        try:
            while (event := await queue.get()) is not None:
                if await request.is_disconnected():
                    break
                yield _sse(event)
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        yield "event: end\ndata: {}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


@router.delete("/{notebook_id}/messages", summary="Clear the notebook's chat")
async def clear_messages(notebook_id: str, container: ContainerDep) -> dict[str, Any]:
    container.repositories.notebooks.get(notebook_id)
    return {"deleted": container.repositories.notebooks.clear_messages(notebook_id)}


# --- documents ------------------------------------------------------------------


@router.post("/{notebook_id}/documents", summary="Generate a document from the sources")
async def create_document(
    notebook_id: str, body: DocumentRequest, container: ContainerDep
) -> dict[str, Any]:
    if body.kind not in ARTIFACT_KINDS:
        raise BadRequestError(
            f"Unknown document type '{body.kind}'.", details={"types": list(ARTIFACT_KINDS)}
        )
    artifact = await container.notebooks.generate(notebook_id, body.kind, body.source_ids)
    return _dump(artifact)


@router.get("/{notebook_id}/documents/{document_id}", summary="One generated document")
async def get_document(
    notebook_id: str, document_id: str, container: ContainerDep
) -> dict[str, Any]:
    return _dump(container.repositories.notebooks.artifact(notebook_id, document_id))


@router.get(
    "/{notebook_id}/documents/{document_id}/markdown",
    summary="Export a document as Markdown",
    response_class=PlainTextResponse,
)
async def document_markdown(
    notebook_id: str, document_id: str, container: ContainerDep
) -> PlainTextResponse:
    artifact = container.repositories.notebooks.artifact(notebook_id, document_id)
    return PlainTextResponse(artifact_markdown(artifact), media_type="text/markdown")


@router.delete("/{notebook_id}/documents/{document_id}", summary="Delete a document")
async def delete_document(
    notebook_id: str, document_id: str, container: ContainerDep
) -> dict[str, Any]:
    container.repositories.notebooks.delete_artifact(notebook_id, document_id)
    return {"deleted": document_id}


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"
