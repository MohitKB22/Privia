"""The notebook service: add sources, answer from them, write documents.

Rules this module keeps:

* Sources are data. Their text is scanned for prompt injection when added (the
  result is shown on the source card), wrapped as untrusted data in every
  prompt, and notebook chat has no access to tools at all.
* Answers come only from retrieved passages. If retrieval finds too little,
  PRIVIA says the notebook does not cover it without calling a model, and an
  answer whose citations do not survive verification is replaced by that same
  message. Citations are rebuilt from stored passages, never from model text.
* Web pages and files on disk go through the same permission checks and guards
  as the assistant's own tools (``browser:read``, ``files:read``, the URL and
  path guards). Cloud models are used only as the router allows.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from privia_llm.base import GenerationOptions, LLMProvider
from privia_llm.chain import Listener
from privia_llm.providers.heuristic import HeuristicProvider
from privia_llm.router import LLMRouter
from privia_security.audit import AuditLogger
from privia_security.injection import scan
from privia_security.paths import PathGuard
from privia_security.policy import PermissionEngine
from privia_security.urls import redact_url
from privia_shared.domain import PageContent
from privia_shared.enums import (
    AuditAction,
    PermissionDecision,
    ProcessingLocation,
    RiskLevel,
    Scope,
)
from privia_shared.errors import (
    BadRequestError,
    LLMInvalidOutputError,
    LLMUnavailableError,
    PermissionDeniedError,
)
from privia_shared.notebook import NotebookArtifact, NotebookMessage, NotebookSource
from privia_shared.permissions import PolicyRequest
from privia_storage.notebooks import NotebookRepository

from . import grounding
from .chunker import chunk_text
from .extract import Extracted, extract, finish, from_text
from .generators import GENERATORS
from .retrieval import Retriever, is_overview

logger = logging.getLogger("privia.notebook")

MAX_SOURCES_PER_NOTEBOOK = 50
MAX_QUESTION_CHARS = 2_000
EXTRACT_TIMEOUT_SECONDS = 120.0
URL_MAX_CHARS = 400_000
ANSWER_OPTIONS = GenerationOptions(temperature=0.1, max_tokens=900, context_tokens=8_192)
DOCUMENT_OPTIONS = GenerationOptions(temperature=0.2, max_tokens=1_800, context_tokens=8_192)
NO_SOURCES = "This notebook has no sources yet. Add a file, a web page or some text first."
OFFLINE_MODEL = "offline-planner:quoted-passages"


class PageReader(Protocol):
    async def open_url(self, url: str, *, max_chars: int = 20_000) -> PageContent: ...


@dataclass
class Answer:
    message: NotebookMessage
    #: Citations the model wrote that pointed at nothing it was given.
    dropped_citations: int = 0


class NotebookService:
    def __init__(
        self,
        repository: NotebookRepository,
        retriever: Retriever,
        router: LLMRouter,
        *,
        permissions: PermissionEngine,
        audit: AuditLogger,
        browser: PageReader,
        path_guard: PathGuard,
        max_upload_bytes: int,
    ) -> None:
        self.repository = repository
        self.retriever = retriever
        self.router = router
        self.permissions = permissions
        self.audit = audit
        self.browser = browser
        self.path_guard = path_guard
        self.max_upload_bytes = max_upload_bytes

    # -- adding sources ---------------------------------------------------------

    async def add_file(
        self, notebook_id: str, filename: str, data: bytes, *, title: str | None = None
    ) -> NotebookSource:
        if len(data) > self.max_upload_bytes:
            raise BadRequestError(
                f"That file is larger than the {self.max_upload_bytes // (1024 * 1024)} MB limit."
            )
        extracted = await self._extract(data, filename)
        if title and title.strip():
            # A title the user typed wins over the one found in the file.
            extracted.title = title.strip()[:200]
        return await self._store(notebook_id, extracted, kind="file", origin=Path(filename).name)

    async def add_text(self, notebook_id: str, title: str, text: str) -> NotebookSource:
        extracted = from_text(text, title.strip() or "Pasted text")
        return await self._store(notebook_id, extracted, kind="text", origin="")

    async def add_url(self, notebook_id: str, url: str, *, session_id: str) -> NotebookSource:
        self._require(session_id, "notebook.add_url", Scope.BROWSER_READ, resources=(url,))
        page = await self.browser.open_url(url, max_chars=URL_MAX_CHARS)
        extracted = finish(
            Extracted(
                title=page.title or redact_url(page.final_url),
                text=page.text,
                media_type=page.content_type or "text/html",
                truncated=page.truncated,
            )
        )
        return await self._store(
            notebook_id, extracted, kind="url", origin=redact_url(page.final_url)
        )

    async def add_path(self, notebook_id: str, path: str, *, session_id: str) -> NotebookSource:
        resolved = self.path_guard.resolve(path, must_exist=True)
        self._require(session_id, "notebook.add_file", Scope.FILES_READ, resources=(str(resolved),))
        if not self.path_guard.is_regular_file(resolved):
            raise BadRequestError("That is not a regular file.")
        self.path_guard.check_size(resolved)
        data = await asyncio.to_thread(resolved.read_bytes)
        extracted = await self._extract(data, resolved.name)
        return await self._store(notebook_id, extracted, kind="path", origin=str(resolved))

    async def _extract(self, data: bytes, filename: str) -> Extracted:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(extract, data, filename), EXTRACT_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as exc:
            raise BadRequestError("Reading that file took too long, so PRIVIA stopped.") from exc

    def _require(
        self, session_id: str, tool_name: str, scope: Scope, *, resources: tuple[str, ...]
    ) -> None:
        """The same check the tool runtime makes, so the Notebook is no side door."""
        result = self.permissions.evaluate(
            PolicyRequest(
                session_id=session_id,
                tool_name=tool_name,
                scopes=(scope,),
                risk_level=RiskLevel.LOW,
                resources=resources,
            )
        )
        if result.decision is not PermissionDecision.ALLOW:
            raise PermissionDeniedError(
                result.reason,
                details={
                    "tool": tool_name,
                    "decision": str(result.decision),
                    "missing_scopes": [s.value for s in result.missing_scopes] or [scope.value],
                    "out_of_scope_resources": list(result.out_of_scope_resources),
                    "resources": list(resources),
                },
            )

    async def _store(
        self, notebook_id: str, extracted: Extracted, *, kind: str, origin: str
    ) -> NotebookSource:
        notebook = self.repository.get(notebook_id)
        if notebook.source_count >= MAX_SOURCES_PER_NOTEBOOK:
            raise BadRequestError(
                f"A notebook holds up to {MAX_SOURCES_PER_NOTEBOOK} sources. "
                "Start another notebook or remove one."
            )
        report = scan(extracted.text, max_chars=len(extracted.text) + 1)
        text = report.sanitized_text
        chunks = chunk_text(text, extracted.page_starts)
        source = self.repository.add_source(
            notebook_id,
            kind=kind,
            title=extracted.title,
            origin=origin,
            media_type=extracted.media_type,
            characters=len(text),
            pages=extracted.pages,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            injection_score=report.score,
            injection_flags=report.flags,
            chunks=[c.as_row() for c in chunks],
        )
        self.audit.record(
            AuditAction.NOTEBOOK_SOURCE_ADDED,
            target=notebook_id,
            detail={
                "source": source.id,
                "kind": kind,
                "title": source.title,
                "characters": source.characters,
                "chunks": source.chunk_count,
                "injection_score": report.score,
                "truncated": extracted.truncated,
            },
        )
        if report.suspicious:
            self.audit.record(
                AuditAction.INJECTION_DETECTED,
                target=notebook_id,
                detail={"source": source.id, "flags": report.flags, "score": report.score},
            )
        await self.retriever.ensure_vectors(notebook_id)
        return source

    def remove_source(self, notebook_id: str, source_id: str) -> None:
        source = self.repository.source(notebook_id, source_id)
        self.repository.delete_source(notebook_id, source_id)
        self.audit.record(
            AuditAction.NOTEBOOK_SOURCE_REMOVED,
            target=notebook_id,
            detail={"source": source_id, "title": source.title},
        )

    def delete_notebook(self, notebook_id: str) -> None:
        notebook = self.repository.get(notebook_id)
        self.repository.delete(notebook_id)
        self.audit.record(
            AuditAction.NOTEBOOK_DELETED,
            target=notebook_id,
            detail={"title": notebook.title, "sources": notebook.source_count},
        )

    # -- answering --------------------------------------------------------------

    async def ask(
        self,
        notebook_id: str,
        question: str,
        *,
        on_token: Callable[[str], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> Answer:
        question = " ".join(question.split())[:MAX_QUESTION_CHARS]
        if not question:
            raise BadRequestError("Ask a question about this notebook's sources.")
        self.repository.get(notebook_id)
        self.repository.add_message(notebook_id, "user", question)

        sources = self.repository.sources(notebook_id)
        if not sources:
            return Answer(self._reply(notebook_id, NO_SOURCES, grounded=False))
        titles = {s.id: s.title for s in sources}

        overview = is_overview(question)
        if overview:
            chunks = self.retriever.spread(notebook_id, [s.id for s in sources], budget=10)
        else:
            hits = await self.retriever.search(notebook_id, question, k=6)
            if not self.retriever.enough_evidence(question, hits):
                return Answer(self._reply(notebook_id, grounding.NOT_IN_SOURCES, grounded=False))
            chunks = [h.chunk for h in hits]
        passages = grounding.label_passages(chunks, titles, budget=grounding.ANSWER_BUDGET_CHARS)

        notify = on_event or (lambda _event: None)
        route = await self.router.route(
            session_id=f"notebook:{notebook_id}", listener=self._listener(notebook_id, notify)
        )
        if _no_model(route):
            checked = (
                grounding.extractive_outline(passages, heading="Overview")
                if overview
                else grounding.extractive_answer(question, passages)
            )
            return Answer(self._reply(notebook_id, checked, location="local", model=OFFLINE_MODEL))

        self._record_cloud(route, notebook_id, purpose="answer")
        provider = route.provider
        messages = grounding.answer_messages(question, passages)
        try:
            raw = await self._generate(provider, messages, ANSWER_OPTIONS, on_token)
        except LLMUnavailableError as exc:
            logger.warning("notebook.model_failed: %s", exc.code)
            notify({"type": "status", "phase": "model", "message": exc.message})
            checked = grounding.extractive_answer(question, passages)
            return Answer(self._reply(notebook_id, checked, location="local", model=OFFLINE_MODEL))
        checked = grounding.verify(raw, passages)
        message = self._reply(
            notebook_id,
            checked,
            location=str(route.location),
            model=f"{provider.name}:{provider.model}",
        )
        return Answer(message, dropped_citations=checked.dropped)

    async def _generate(
        self,
        provider: LLMProvider,
        messages: Sequence[Any],
        options: GenerationOptions,
        on_token: Callable[[str], None] | None,
    ) -> str:
        if on_token is None:
            return (await provider.generate(messages, options)).text
        parts: list[str] = []
        async for piece in provider.stream(messages, options):
            parts.append(piece)
            on_token(piece)
        return "".join(parts)

    def _reply(
        self,
        notebook_id: str,
        answer: grounding.Checked | str,
        *,
        grounded: bool = True,
        location: str = "local",
        model: str | None = None,
    ) -> NotebookMessage:
        if isinstance(answer, str):
            return self.repository.add_message(
                notebook_id, "assistant", answer, grounded=grounded, processing_location=location
            )
        return self.repository.add_message(
            notebook_id,
            "assistant",
            answer.text,
            citations=answer.citations,
            grounded=answer.grounded,
            processing_location=location,
            model_used=model,
        )

    def _listener(self, notebook_id: str, notify: Callable[[dict[str, Any]], None]) -> Listener:
        def on_switch(event: dict[str, Any]) -> None:
            notify({"type": "status", "phase": "model", "message": event["message"]})
            self.audit.record(
                AuditAction.MODEL_SWITCHED,
                target=notebook_id,
                detail={k: event[k] for k in ("from", "to", "reason", "to_location")},
            )

        return on_switch

    def _record_cloud(self, route: Any, notebook_id: str, *, purpose: str) -> None:
        if route.location is ProcessingLocation.CLOUD:
            self.audit.record(
                AuditAction.CLOUD_REQUEST,
                target=notebook_id,
                detail={
                    "provider": route.provider.name,
                    "model": route.provider.model,
                    "reason": route.reason,
                    "purpose": f"notebook {purpose}",
                },
            )

    # -- documents --------------------------------------------------------------

    async def generate(
        self,
        notebook_id: str,
        kind: str,
        source_ids: Sequence[str] | None = None,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> NotebookArtifact:
        generator = GENERATORS.get(kind)
        if generator is None:
            raise BadRequestError(
                f"Unknown document type '{kind}'.", details={"types": sorted(GENERATORS)}
            )
        notebook = self.repository.get(notebook_id)
        sources = (
            [self.repository.source(notebook_id, sid) for sid in dict.fromkeys(source_ids)]
            if source_ids
            else self.repository.sources(notebook_id)
        )
        if not sources:
            raise BadRequestError(NO_SOURCES)
        if len(sources) < generator.min_sources:
            raise BadRequestError(
                f"A {generator.title.lower()} needs at least {generator.min_sources} sources."
            )
        titles = {s.id: s.title for s in sources}
        chunks = self.retriever.spread(notebook_id, [s.id for s in sources], budget=16)
        passages = grounding.label_passages(chunks, titles, budget=grounding.DOCUMENT_BUDGET_CHARS)
        heading = (
            f"{generator.title}: {sources[0].title}"
            if len(sources) == 1
            else f"{generator.title}: {notebook.title}"
        )

        notify = on_event or (lambda _event: None)
        route = await self.router.route(
            session_id=f"notebook:{notebook_id}", listener=self._listener(notebook_id, notify)
        )
        if _no_model(route):
            if not generator.works_offline:
                raise LLMUnavailableError(
                    f"A {generator.title.lower()} needs a language model. Start Ollama, or "
                    "allow a cloud model, then try again."
                )
            checked = grounding.extractive_outline(passages, heading=heading)
            location, model = "local", OFFLINE_MODEL
        else:
            self._record_cloud(route, notebook_id, purpose=generator.kind)
            provider = route.provider
            try:
                raw = await self._generate(
                    provider,
                    grounding.document_messages(generator.instruction, passages),
                    DOCUMENT_OPTIONS,
                    None,
                )
            except LLMUnavailableError as exc:
                if not generator.works_offline:
                    raise
                notify({"type": "status", "phase": "model", "message": exc.message})
                raw = None
            if raw is None:
                checked = grounding.extractive_outline(passages, heading=heading)
                location, model = "local", OFFLINE_MODEL
            else:
                checked = grounding.verify(raw, passages)
                if not checked.grounded:
                    raise LLMInvalidOutputError(
                        "The model's draft could not be tied to the sources, so it was not "
                        "saved. Try again, or choose fewer sources."
                    )
                location, model = str(route.location), f"{provider.name}:{provider.model}"
        return self.repository.add_artifact(
            notebook_id,
            kind=generator.kind,
            title=heading,
            content=checked.text,
            citations=checked.citations,
            source_ids=[s.id for s in sources],
            processing_location=location,
            model_used=model,
        )


def _no_model(route: Any) -> bool:
    """The offline planner composes replies from templates; it cannot read sources."""
    return bool(route.degraded) or isinstance(route.provider, HeuristicProvider)


def artifact_markdown(artifact: NotebookArtifact) -> str:
    """The document as Markdown, with its citations listed at the end."""
    lines = [artifact.content.rstrip(), "", "---", "", "## Sources", ""]
    for citation in artifact.citations:
        where = citation.source_title + (f", page {citation.page}" if citation.page else "")
        lines.append(f"- **[{citation.label}]** {where}: “{citation.excerpt}”")
    lines.append("")
    lines.append(f"_Generated by PRIVIA ({artifact.model_used or 'local'}) from notebook sources._")
    return "\n".join(lines) + "\n"
