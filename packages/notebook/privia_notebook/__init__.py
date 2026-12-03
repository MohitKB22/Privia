"""PRIVIA Notebook: answers grounded in the sources you add, with verified citations."""

from __future__ import annotations

from .chunker import Chunk, chunk_text
from .extract import Extracted, extract, from_text
from .generators import GENERATORS, Generator
from .grounding import INSUFFICIENT, NOT_IN_SOURCES, verify
from .retrieval import Hit, Retriever, terms
from .service import Answer, NotebookService, artifact_markdown

__all__ = [
    "GENERATORS",
    "INSUFFICIENT",
    "NOT_IN_SOURCES",
    "Answer",
    "Chunk",
    "Extracted",
    "Generator",
    "Hit",
    "NotebookService",
    "Retriever",
    "artifact_markdown",
    "chunk_text",
    "extract",
    "from_text",
    "terms",
    "verify",
]
