"""Notebook types: sources, chunks, grounded answers and generated documents."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import PriviaModel

SourceKind = Literal["file", "url", "text", "path"]
ArtifactKind = Literal["summary", "compare", "study_guide", "faq", "quiz", "flashcards", "brief"]
ARTIFACT_KINDS: tuple[str, ...] = (
    "summary",
    "compare",
    "study_guide",
    "faq",
    "quiz",
    "flashcards",
    "brief",
)


class Notebook(PriviaModel):
    id: str
    title: str
    description: str = ""
    created_at: datetime
    updated_at: datetime
    source_count: int = 0


class NotebookSource(PriviaModel):
    id: str
    notebook_id: str
    kind: SourceKind
    title: str
    #: File name, allowed path or URL. Never the content.
    origin: str = ""
    media_type: str = ""
    characters: int = 0
    pages: int | None = None
    chunk_count: int = 0
    sha256: str
    #: Prompt-injection score of the extracted text (0 to 100) and what matched.
    injection_score: int = 0
    injection_flags: tuple[str, ...] = ()
    created_at: datetime


class NotebookChunk(PriviaModel):
    id: str
    notebook_id: str
    source_id: str
    ordinal: int
    text: str
    heading: str = ""
    page: int | None = None
    char_start: int
    char_end: int


class Citation(PriviaModel):
    """A reference to a passage that was actually retrieved and shown to the model.

    Every field is taken from the stored chunk, never from model output, so a
    citation can only point at text that exists in the notebook.
    """

    label: str
    source_id: str
    source_title: str
    chunk_id: str
    page: int | None = None
    heading: str = ""
    excerpt: str = Field(default="", max_length=600)


class NotebookMessage(PriviaModel):
    id: str
    notebook_id: str
    role: Literal["user", "assistant"]
    content: str
    citations: tuple[Citation, ...] = ()
    #: False when PRIVIA could not support the answer from the sources.
    grounded: bool = True
    processing_location: str = "local"
    model_used: str | None = None
    created_at: datetime


class NotebookArtifact(PriviaModel):
    id: str
    notebook_id: str
    kind: ArtifactKind
    title: str
    content: str
    citations: tuple[Citation, ...] = ()
    source_ids: tuple[str, ...] = ()
    processing_location: str = "local"
    model_used: str | None = None
    created_at: datetime
