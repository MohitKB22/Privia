"""Notebook persistence.

Every method that reads or writes sources, chunks, vectors, messages or
artifacts takes a ``notebook_id`` and filters on it. That is what keeps one
notebook from ever seeing another notebook's sources, so it is enforced here
rather than left to callers.
"""

from __future__ import annotations

import builtins
from collections.abc import Sequence
from typing import Any

from sqlalchemy import text

from privia_shared.errors import ConflictError, NotFoundError
from privia_shared.ids import new_id, utcnow
from privia_shared.notebook import (
    Citation,
    Notebook,
    NotebookArtifact,
    NotebookChunk,
    NotebookMessage,
    NotebookSource,
)

from .engine import json_dumps, json_loads
from .repositories import BaseRepository, _fts_query, _parse_dt, pack_vector, unpack_vector


class NotebookRepository(BaseRepository):
    # -- notebooks --------------------------------------------------------------

    def create(self, title: str, description: str = "") -> Notebook:
        nid = new_id("nb")
        now = utcnow().isoformat()
        self.db.execute(
            "INSERT INTO notebooks (id, title, description, created_at, updated_at) "
            "VALUES (:id, :t, :d, :now, :now)",
            {"id": nid, "t": title, "d": description, "now": now},
        )
        return self.get(nid)

    def get(self, notebook_id: str) -> Notebook:
        row = self.db.fetch_one(
            "SELECT n.*, (SELECT COUNT(*) FROM notebook_sources s WHERE s.notebook_id = n.id) "
            "AS source_count FROM notebooks n WHERE n.id = :id",
            {"id": notebook_id},
        )
        if row is None:
            raise NotFoundError("That notebook does not exist.", details={"notebook": notebook_id})
        return _notebook(row)

    def list(self) -> builtins.list[Notebook]:
        rows = self.db.fetch_all(
            "SELECT n.*, (SELECT COUNT(*) FROM notebook_sources s WHERE s.notebook_id = n.id) "
            "AS source_count FROM notebooks n ORDER BY n.updated_at DESC"
        )
        return [_notebook(r) for r in rows]

    def update(
        self, notebook_id: str, *, title: str | None = None, description: str | None = None
    ) -> Notebook:
        current = self.get(notebook_id)
        self.db.execute(
            "UPDATE notebooks SET title = :t, description = :d, updated_at = :now WHERE id = :id",
            {
                "id": notebook_id,
                "t": title if title is not None else current.title,
                "d": description if description is not None else current.description,
                "now": utcnow().isoformat(),
            },
        )
        return self.get(notebook_id)

    def touch(self, notebook_id: str) -> None:
        self.db.execute(
            "UPDATE notebooks SET updated_at = :now WHERE id = :id",
            {"id": notebook_id, "now": utcnow().isoformat()},
        )

    def delete(self, notebook_id: str) -> None:
        self.get(notebook_id)
        with self.db.connect() as conn:
            # Chunks first, row by row through the trigger, so the full-text
            # index never keeps text from a deleted notebook.
            conn.execute(
                text("DELETE FROM notebook_chunks WHERE notebook_id = :id"), {"id": notebook_id}
            )
            conn.execute(text("DELETE FROM notebooks WHERE id = :id"), {"id": notebook_id})

    # -- sources ----------------------------------------------------------------

    def add_source(
        self,
        notebook_id: str,
        *,
        kind: str,
        title: str,
        origin: str,
        media_type: str,
        characters: int,
        pages: int | None,
        sha256: str,
        injection_score: int,
        injection_flags: Sequence[str],
        chunks: Sequence[dict[str, Any]],
    ) -> NotebookSource:
        """Store a source and its chunks in one transaction."""
        self.get(notebook_id)
        if self.db.fetch_one(
            "SELECT id FROM notebook_sources WHERE notebook_id = :nb AND sha256 = :h",
            {"nb": notebook_id, "h": sha256},
        ):
            raise ConflictError("This notebook already has a source with exactly this text.")
        sid = new_id("src")
        now = utcnow().isoformat()
        with self.db.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO notebook_sources (id, notebook_id, kind, title, origin, "
                    "media_type, characters, pages, chunk_count, sha256, injection_score, "
                    "injection_flags_json, created_at) VALUES (:id, :nb, :kind, :title, "
                    ":origin, :mt, :chars, :pages, :count, :sha, :score, :flags, :now)"
                ),
                {
                    "id": sid,
                    "nb": notebook_id,
                    "kind": kind,
                    "title": title,
                    "origin": origin,
                    "mt": media_type,
                    "chars": characters,
                    "pages": pages,
                    "count": len(chunks),
                    "sha": sha256,
                    "score": injection_score,
                    "flags": json_dumps(list(injection_flags)),
                    "now": now,
                },
            )
            for ordinal, chunk in enumerate(chunks):
                conn.execute(
                    text(
                        "INSERT INTO notebook_chunks (id, notebook_id, source_id, ordinal, text, "
                        "heading, page, char_start, char_end) VALUES (:id, :nb, :sid, :o, :t, "
                        ":h, :p, :s, :e)"
                    ),
                    {
                        "id": new_id("chk"),
                        "nb": notebook_id,
                        "sid": sid,
                        "o": ordinal,
                        "t": chunk["text"],
                        "h": chunk.get("heading", ""),
                        "p": chunk.get("page"),
                        "s": chunk["char_start"],
                        "e": chunk["char_end"],
                    },
                )
            conn.execute(
                text("UPDATE notebooks SET updated_at = :now WHERE id = :id"),
                {"id": notebook_id, "now": now},
            )
        return self.source(notebook_id, sid)

    def source(self, notebook_id: str, source_id: str) -> NotebookSource:
        row = self.db.fetch_one(
            "SELECT * FROM notebook_sources WHERE id = :id AND notebook_id = :nb",
            {"id": source_id, "nb": notebook_id},
        )
        if row is None:
            raise NotFoundError("That source is not in this notebook.")
        return _source(row)

    def sources(self, notebook_id: str) -> builtins.list[NotebookSource]:
        rows = self.db.fetch_all(
            "SELECT * FROM notebook_sources WHERE notebook_id = :nb ORDER BY created_at",
            {"nb": notebook_id},
        )
        return [_source(r) for r in rows]

    def delete_source(self, notebook_id: str, source_id: str) -> None:
        self.source(notebook_id, source_id)
        with self.db.connect() as conn:
            conn.execute(
                text("DELETE FROM notebook_chunks WHERE source_id = :sid AND notebook_id = :nb"),
                {"sid": source_id, "nb": notebook_id},
            )
            conn.execute(
                text("DELETE FROM notebook_sources WHERE id = :sid AND notebook_id = :nb"),
                {"sid": source_id, "nb": notebook_id},
            )

    # -- chunks -----------------------------------------------------------------

    def chunks(
        self, notebook_id: str, source_id: str | None = None, *, limit: int = 5000
    ) -> builtins.list[NotebookChunk]:
        if source_id is None:
            rows = self.db.fetch_all(
                "SELECT * FROM notebook_chunks WHERE notebook_id = :nb "
                "ORDER BY source_id, ordinal LIMIT :n",
                {"nb": notebook_id, "n": limit},
            )
        else:
            rows = self.db.fetch_all(
                "SELECT * FROM notebook_chunks WHERE notebook_id = :nb AND source_id = :sid "
                "ORDER BY ordinal LIMIT :n",
                {"nb": notebook_id, "sid": source_id, "n": limit},
            )
        return [_chunk(r) for r in rows]

    def chunks_by_id(self, notebook_id: str, chunk_ids: Sequence[str]) -> dict[str, NotebookChunk]:
        found: dict[str, NotebookChunk] = {}
        for chunk_id in chunk_ids:
            row = self.db.fetch_one(
                "SELECT * FROM notebook_chunks WHERE id = :id AND notebook_id = :nb",
                {"id": chunk_id, "nb": notebook_id},
            )
            if row is not None:
                found[chunk_id] = _chunk(row)
        return found

    def keyword_search(
        self, notebook_id: str, terms: Sequence[str], *, limit: int = 30
    ) -> builtins.list[tuple[NotebookChunk, float]]:
        """BM25 over this notebook's chunks. Higher score is better."""
        if not terms:
            return []
        rows = self.db.fetch_all(
            "SELECT c.*, bm25(notebook_chunks_fts) AS score FROM notebook_chunks_fts f "
            "JOIN notebook_chunks c ON c.rowid = f.rowid "
            "WHERE notebook_chunks_fts MATCH :q AND c.notebook_id = :nb "
            "ORDER BY score LIMIT :n",
            {"q": _fts_query(" ".join(terms)), "nb": notebook_id, "n": limit},
        )
        # SQLite's bm25() is lower-is-better; flip it so callers can sort descending.
        return [(_chunk(r), -float(r["score"])) for r in rows]

    # -- vectors ----------------------------------------------------------------

    def chunks_without_vectors(
        self, notebook_id: str, model: str, *, limit: int = 256
    ) -> builtins.list[NotebookChunk]:
        rows = self.db.fetch_all(
            "SELECT c.* FROM notebook_chunks c LEFT JOIN notebook_chunk_vectors v "
            "ON v.chunk_id = c.id AND v.model = :m "
            "WHERE c.notebook_id = :nb AND v.chunk_id IS NULL ORDER BY c.source_id, c.ordinal "
            "LIMIT :n",
            {"nb": notebook_id, "m": model, "n": limit},
        )
        return [_chunk(r) for r in rows]

    def save_vectors(
        self, notebook_id: str, model: str, vectors: Sequence[tuple[str, Sequence[float]]]
    ) -> None:
        with self.db.connect() as conn:
            for chunk_id, vector in vectors:
                conn.execute(
                    text(
                        "INSERT INTO notebook_chunk_vectors (chunk_id, notebook_id, model, dim, "
                        "vector_blob) VALUES (:c, :nb, :m, :d, :b) ON CONFLICT(chunk_id) DO "
                        "UPDATE SET model = excluded.model, dim = excluded.dim, "
                        "vector_blob = excluded.vector_blob"
                    ),
                    {
                        "c": chunk_id,
                        "nb": notebook_id,
                        "m": model,
                        "d": len(vector),
                        "b": pack_vector(vector),
                    },
                )

    def vectors(
        self, notebook_id: str, model: str
    ) -> builtins.list[tuple[str, builtins.list[float]]]:
        rows = self.db.fetch_all(
            "SELECT chunk_id, vector_blob FROM notebook_chunk_vectors "
            "WHERE notebook_id = :nb AND model = :m",
            {"nb": notebook_id, "m": model},
        )
        return [(r["chunk_id"], unpack_vector(r["vector_blob"])) for r in rows]

    # -- messages ---------------------------------------------------------------

    def add_message(
        self,
        notebook_id: str,
        role: str,
        content: str,
        *,
        citations: Sequence[Citation] = (),
        grounded: bool = True,
        processing_location: str = "local",
        model_used: str | None = None,
    ) -> NotebookMessage:
        mid = new_id("nbm")
        self.db.execute(
            "INSERT INTO notebook_messages (id, notebook_id, role, content, citations_json, "
            "grounded, processing_location, model_used, created_at) VALUES (:id, :nb, :r, :c, "
            ":cit, :g, :loc, :m, :now)",
            {
                "id": mid,
                "nb": notebook_id,
                "r": role,
                "c": content,
                "cit": json_dumps([c.model_dump(mode="json") for c in citations]),
                "g": 1 if grounded else 0,
                "loc": processing_location,
                "m": model_used,
                "now": utcnow().isoformat(),
            },
        )
        row = self.db.fetch_one("SELECT * FROM notebook_messages WHERE id = :id", {"id": mid})
        assert row is not None
        return _message(row)

    def messages(self, notebook_id: str, *, limit: int = 200) -> builtins.list[NotebookMessage]:
        rows = self.db.fetch_all(
            "SELECT * FROM (SELECT * FROM notebook_messages WHERE notebook_id = :nb "
            "ORDER BY created_at DESC, id DESC LIMIT :n) ORDER BY created_at, id",
            {"nb": notebook_id, "n": limit},
        )
        return [_message(r) for r in rows]

    def clear_messages(self, notebook_id: str) -> int:
        count = int(
            self.db.scalar(
                "SELECT COUNT(*) FROM notebook_messages WHERE notebook_id = :nb",
                {"nb": notebook_id},
            )
            or 0
        )
        self.db.execute(
            "DELETE FROM notebook_messages WHERE notebook_id = :nb", {"nb": notebook_id}
        )
        return count

    # -- artifacts --------------------------------------------------------------

    def add_artifact(
        self,
        notebook_id: str,
        *,
        kind: str,
        title: str,
        content: str,
        citations: Sequence[Citation],
        source_ids: Sequence[str],
        processing_location: str,
        model_used: str | None,
    ) -> NotebookArtifact:
        aid = new_id("art")
        self.db.execute(
            "INSERT INTO notebook_artifacts (id, notebook_id, kind, title, content, "
            "citations_json, source_ids_json, processing_location, model_used, created_at) "
            "VALUES (:id, :nb, :k, :t, :c, :cit, :src, :loc, :m, :now)",
            {
                "id": aid,
                "nb": notebook_id,
                "k": kind,
                "t": title,
                "c": content,
                "cit": json_dumps([c.model_dump(mode="json") for c in citations]),
                "src": json_dumps(list(source_ids)),
                "loc": processing_location,
                "m": model_used,
                "now": utcnow().isoformat(),
            },
        )
        return self.artifact(notebook_id, aid)

    def artifact(self, notebook_id: str, artifact_id: str) -> NotebookArtifact:
        row = self.db.fetch_one(
            "SELECT * FROM notebook_artifacts WHERE id = :id AND notebook_id = :nb",
            {"id": artifact_id, "nb": notebook_id},
        )
        if row is None:
            raise NotFoundError("That document is not in this notebook.")
        return _artifact(row)

    def artifacts(self, notebook_id: str) -> builtins.list[NotebookArtifact]:
        rows = self.db.fetch_all(
            "SELECT * FROM notebook_artifacts WHERE notebook_id = :nb ORDER BY created_at DESC",
            {"nb": notebook_id},
        )
        return [_artifact(r) for r in rows]

    def delete_artifact(self, notebook_id: str, artifact_id: str) -> None:
        self.artifact(notebook_id, artifact_id)
        self.db.execute(
            "DELETE FROM notebook_artifacts WHERE id = :id AND notebook_id = :nb",
            {"id": artifact_id, "nb": notebook_id},
        )

    # -- privacy ----------------------------------------------------------------

    def export(self) -> builtins.list[dict[str, Any]]:
        """Everything stored for every notebook, for the data export."""
        out: builtins.list[dict[str, Any]] = []
        for notebook in self.list():
            out.append(
                {
                    "notebook": notebook.model_dump(mode="json"),
                    "sources": [
                        {
                            **s.model_dump(mode="json"),
                            "text": "\n".join(c.text for c in self.chunks(notebook.id, s.id)),
                        }
                        for s in self.sources(notebook.id)
                    ],
                    "messages": [m.model_dump(mode="json") for m in self.messages(notebook.id)],
                    "documents": [a.model_dump(mode="json") for a in self.artifacts(notebook.id)],
                }
            )
        return out

    def purge(self) -> int:
        count = len(self.list())
        self.db.execute("DELETE FROM notebook_chunks")
        self.db.execute("DELETE FROM notebooks")
        return count


def _notebook(row: dict[str, Any]) -> Notebook:
    return Notebook(
        id=row["id"],
        title=row["title"],
        description=row.get("description") or "",
        created_at=_parse_dt(row["created_at"]),
        updated_at=_parse_dt(row["updated_at"]),
        source_count=int(row.get("source_count") or 0),
    )


def _source(row: dict[str, Any]) -> NotebookSource:
    return NotebookSource(
        id=row["id"],
        notebook_id=row["notebook_id"],
        kind=row["kind"],
        title=row["title"],
        origin=row.get("origin") or "",
        media_type=row.get("media_type") or "",
        characters=int(row.get("characters") or 0),
        pages=row.get("pages"),
        chunk_count=int(row.get("chunk_count") or 0),
        sha256=row["sha256"],
        injection_score=int(row.get("injection_score") or 0),
        injection_flags=tuple(json_loads(row.get("injection_flags_json"), [])),
        created_at=_parse_dt(row["created_at"]),
    )


def _chunk(row: dict[str, Any]) -> NotebookChunk:
    return NotebookChunk(
        id=row["id"],
        notebook_id=row["notebook_id"],
        source_id=row["source_id"],
        ordinal=int(row["ordinal"]),
        text=row["text"],
        heading=row.get("heading") or "",
        page=row.get("page"),
        char_start=int(row["char_start"]),
        char_end=int(row["char_end"]),
    )


def _message(row: dict[str, Any]) -> NotebookMessage:
    return NotebookMessage(
        id=row["id"],
        notebook_id=row["notebook_id"],
        role=row["role"],
        content=row["content"],
        citations=tuple(Citation(**c) for c in json_loads(row.get("citations_json"), [])),
        grounded=bool(row.get("grounded", 1)),
        processing_location=row.get("processing_location") or "local",
        model_used=row.get("model_used"),
        created_at=_parse_dt(row["created_at"]),
    )


def _artifact(row: dict[str, Any]) -> NotebookArtifact:
    return NotebookArtifact(
        id=row["id"],
        notebook_id=row["notebook_id"],
        kind=row["kind"],
        title=row["title"],
        content=row["content"],
        citations=tuple(Citation(**c) for c in json_loads(row.get("citations_json"), [])),
        source_ids=tuple(json_loads(row.get("source_ids_json"), [])),
        processing_location=row.get("processing_location") or "local",
        model_used=row.get("model_used"),
        created_at=_parse_dt(row["created_at"]),
    )
