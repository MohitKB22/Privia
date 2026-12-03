"""Split text into passages small enough to cite precisely.

Passages follow the document's own structure: paragraphs are kept whole where
possible, Markdown-style headings travel with the passages under them, and the
page a passage starts on is recorded so a citation can say "page 4". Offsets
always point into the stored text, so an excerpt can be shown exactly.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

#: A passage aims for this many characters (roughly 300 tokens) ...
TARGET_CHARS = 1_200
#: ... and is never longer than this.
MAX_CHARS = 1_800
MAX_CHUNKS = 4_000

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_PARAGRAPH = re.compile(r"\S(?:.|\n(?!\s*\n))*", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"')\]]*\s+(?=[A-Z0-9\"'(\[])")


@dataclass
class Chunk:
    text: str
    heading: str
    page: int | None
    char_start: int
    char_end: int

    def as_row(self) -> dict[str, object]:
        return {
            "text": self.text,
            "heading": self.heading,
            "page": self.page,
            "char_start": self.char_start,
            "char_end": self.char_end,
        }


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_END.split(text)]
    return [p for p in parts if p]


def _pieces(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Break one over-long paragraph at sentence ends, then hard, if needed."""
    spans: list[tuple[int, int]] = []
    cursor = start
    while end - cursor > MAX_CHARS:
        window = text[cursor : cursor + MAX_CHARS]
        cut = -1
        for match in _SENTENCE_END.finditer(window):
            if match.start() >= TARGET_CHARS // 2:
                cut = match.start()
        if cut <= 0:
            space = window.rfind(" ", TARGET_CHARS // 2)
            cut = space if space > 0 else MAX_CHARS
        spans.append((cursor, cursor + cut))
        cursor += cut
        while cursor < end and text[cursor].isspace():
            cursor += 1
    if cursor < end:
        spans.append((cursor, end))
    return spans


def chunk_text(text: str, page_starts: list[int] | None = None) -> list[Chunk]:
    page_starts = page_starts or []

    def page_of(offset: int) -> int | None:
        if not page_starts:
            return None
        return max(1, bisect.bisect_right(page_starts, offset))

    chunks: list[Chunk] = []
    heading = ""
    current: list[tuple[int, int]] = []
    current_heading = ""

    def flush() -> None:
        nonlocal current
        if not current:
            return
        start, end = current[0][0], current[-1][1]
        body = text[start:end].strip()
        if body:
            chunks.append(Chunk(body, current_heading, page_of(start), start, end))
        current = []

    for match in _PARAGRAPH.finditer(text):
        start, end = match.start(), match.end()
        while end > start and text[end - 1].isspace():
            end -= 1
        heading_match = _HEADING.match(text[start:end].split("\n", 1)[0])
        if heading_match:
            # A heading starts a new passage and labels the ones after it.
            flush()
            heading = heading_match.group(2).strip()[:200]
        for piece_start, piece_end in _pieces(text, start, end):
            size = (current[-1][1] - current[0][0]) if current else 0
            new_page = bool(current) and page_of(piece_start) != page_of(current[0][0])
            # A passage never spans two pages, so "page 4" in a citation is exact.
            if current and (new_page or size + (piece_end - piece_start) > TARGET_CHARS):
                flush()
            if not current:
                current_heading = heading
            current.append((piece_start, piece_end))
            if len(chunks) >= MAX_CHUNKS:
                return chunks
    flush()
    return chunks[:MAX_CHUNKS]
