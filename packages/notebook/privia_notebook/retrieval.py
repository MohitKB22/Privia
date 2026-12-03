"""Hybrid retrieval over one notebook: BM25 keywords plus embeddings.

The two rankings are fused with reciprocal rank fusion, which needs no score
calibration between them. Separately, every hit gets a *coverage* figure (the
share of the question's content words it contains). Coverage is what decides
whether the notebook holds enough evidence to answer at all; when it does not,
PRIVIA says so instead of asking a model to improvise.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from privia_embeddings.base import Embedder, cosine_similarity
from privia_shared.notebook import NotebookChunk
from privia_storage.notebooks import NotebookRepository

logger = logging.getLogger("privia.notebook")

RRF_K = 60
#: Embedding batches per call to :meth:`Retriever.ensure_vectors`.
EMBED_BATCH = 64
EMBED_MAX_PER_CALL = 2_048
#: A real embedding model (not the offline hashed one) can find a passage that
#: shares no words with the question; this similarity counts as evidence.
SEMANTIC_EVIDENCE = 0.6

_STOPWORD_TEXT = """
a about above after again against all am an and any are as at be because been before
being below between both but by can could did do does doing down during each few for
from further had has have having he her here hers herself him himself his how i if in
into is it its itself just me more most my myself no nor not now of off on once only or
other our ours ourselves out over own same she should so some such than that the their
theirs them themselves then there these they this those through to too under until up
very was we were what when where which while who whom why will with would you your yours
yourself yourselves tell say says said according document documents source sources
notebook please give explain describe mention mentioned does do did also much many
several every lot lots kind kinds sort way ways thing things anything something
"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())
#: Common irregular verb forms, so "grow" finds "grew" and "fall" finds "fell".
IRREGULAR = {
    "grew": "grow",
    "grown": "grow",
    "rose": "rise",
    "risen": "rise",
    "fell": "fall",
    "fallen": "fall",
    "went": "go",
    "gone": "go",
    "made": "make",
    "took": "take",
    "taken": "take",
    "began": "begin",
    "begun": "begin",
    "won": "win",
    "lost": "lose",
    "paid": "pay",
    "spent": "spend",
    "sold": "sell",
    "bought": "buy",
    "built": "build",
    "held": "hold",
    "led": "lead",
    "met": "meet",
    "ran": "run",
    "saw": "see",
    "seen": "see",
    "found": "find",
    "gave": "give",
    "given": "give",
    "knew": "know",
    "known": "know",
    "thought": "think",
    "wrote": "write",
    "written": "write",
    "chose": "choose",
    "chosen": "choose",
    "drove": "drive",
    "driven": "drive",
    "brought": "bring",
    "caught": "catch",
    "taught": "teach",
    "left": "leave",
    "felt": "feel",
    "kept": "keep",
    "told": "tell",
    "ate": "eat",
    "eaten": "eat",
    "slept": "sleep",
    "spoke": "speak",
    "spoken": "speak",
    "stood": "stand",
    "understood": "understand",
    "rode": "ride",
}

_OVERVIEW = re.compile(
    r"(?i)\b(summar(y|ise|ize|ising|izing)|overview|tl;?dr|main (points|ideas|themes)|"
    r"key (points|ideas|takeaways|themes)|what (is|are) (this|these|the) (document|file|"
    r"notebook|sources?|paper|article)s? about|outline)\b"
)
_TOKEN = re.compile(r"[a-z0-9]+")


def terms(text: str) -> list[str]:
    """Content words of ``text``, lower-cased, in order, without duplicates."""
    seen: list[str] = []
    for token in _TOKEN.findall(text.lower()):
        if len(token) < 2 or token in STOPWORDS or token in seen:
            continue
        seen.append(token)
    return seen[:24]


def stem(token: str) -> str:
    """Crude but predictable: "conclusion" and "concluded" both become "conclu"."""
    token = IRREGULAR.get(token, token)
    if len(token) > 6:
        return token[:6]
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def coverage(query_terms: Sequence[str], text: str) -> float:
    if not query_terms:
        return 0.0
    wanted = {stem(t) for t in query_terms}
    present = {stem(t) for t in _TOKEN.findall(text.lower())}
    return len(wanted & present) / len(wanted)


def is_overview(question: str) -> bool:
    return bool(_OVERVIEW.search(question))


@dataclass
class Hit:
    chunk: NotebookChunk
    score: float
    coverage: float
    similarity: float = 0.0


class Retriever:
    def __init__(self, repository: NotebookRepository, embedder: Embedder) -> None:
        self.repository = repository
        self.embedder = embedder

    @property
    def semantic(self) -> bool:
        """True when the embedder captures meaning, not just shared n-grams."""
        return not str(self.embedder.model).startswith("local-hash")

    async def ensure_vectors(self, notebook_id: str) -> int:
        """Embed chunks that have no vector for the current embedding model."""
        done = 0
        while done < EMBED_MAX_PER_CALL:
            pending = self.repository.chunks_without_vectors(
                notebook_id, self.embedder.model, limit=EMBED_BATCH
            )
            if not pending:
                break
            try:
                vectors = await self.embedder.embed([c.text for c in pending])
            except Exception as exc:
                # Keyword search still works; vectors are added on a later call.
                logger.warning("notebook.embed_failed: %s", type(exc).__name__)
                break
            self.repository.save_vectors(
                notebook_id,
                self.embedder.model,
                [(c.id, v) for c, v in zip(pending, vectors, strict=False)],
            )
            done += len(pending)
        return done

    async def search(self, notebook_id: str, question: str, *, k: int = 6) -> list[Hit]:
        query_terms = terms(question)
        keyword = self.repository.keyword_search(notebook_id, query_terms, limit=30)

        similarities: dict[str, float] = {}
        try:
            await self.ensure_vectors(notebook_id)
            query_vector = await self.embedder.embed_one(question)
            for chunk_id, vector in self.repository.vectors(notebook_id, self.embedder.model):
                similarities[chunk_id] = cosine_similarity(query_vector, vector)
        except Exception as exc:
            logger.warning("notebook.vector_search_failed: %s", type(exc).__name__)
        semantic_rank = sorted(similarities, key=lambda c: similarities[c], reverse=True)[:30]

        fused: dict[str, float] = {}
        chunks: dict[str, NotebookChunk] = {}
        for rank, (chunk, _score) in enumerate(keyword):
            fused[chunk.id] = fused.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank + 1)
            chunks[chunk.id] = chunk
        for rank, chunk_id in enumerate(semantic_rank):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
        missing = [c for c in fused if c not in chunks]
        chunks.update(self.repository.chunks_by_id(notebook_id, missing))

        hits = [
            Hit(
                chunk=chunks[chunk_id],
                score=score,
                coverage=coverage(
                    query_terms, chunks[chunk_id].text + " " + chunks[chunk_id].heading
                ),
                similarity=similarities.get(chunk_id, 0.0),
            )
            for chunk_id, score in fused.items()
            if chunk_id in chunks
        ]
        hits.sort(key=lambda h: (h.score, h.coverage), reverse=True)
        return hits[:k]

    def enough_evidence(self, question: str, hits: Sequence[Hit]) -> bool:
        """Whether the hits plausibly answer the question. Errs towards "no"."""
        if not hits:
            return False
        query_terms = terms(question)
        if not query_terms:
            return False
        best = max(h.coverage for h in hits)
        if best >= 0.5 or (best >= 0.34 and len(query_terms) >= 4):
            return True
        return self.semantic and max(h.similarity for h in hits) >= SEMANTIC_EVIDENCE

    def spread(
        self, notebook_id: str, source_ids: Sequence[str], *, budget: int = 16
    ) -> list[NotebookChunk]:
        """Passages spaced evenly through each source, for summaries and guides."""
        if not source_ids:
            return []
        per_source = max(1, budget // len(source_ids))
        picked: list[NotebookChunk] = []
        for source_id in source_ids:
            chunks = self.repository.chunks(notebook_id, source_id)
            if not chunks:
                continue
            if len(chunks) <= per_source:
                picked.extend(chunks)
                continue
            step = len(chunks) / per_source
            picked.extend(chunks[int(i * step)] for i in range(per_source))
        return picked[:budget]
