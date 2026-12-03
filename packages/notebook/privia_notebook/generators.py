"""Documents generated from a notebook's sources.

Each is a prompt over passages spread through the chosen sources, checked with
the same citation verification as answers. Summaries, study guides and briefs
fall back to quoted outlines when no model is running; the others need a model
and say so rather than producing something that only looks right.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Generator:
    kind: str
    title: str
    instruction: str
    #: Can be produced, as a quoted outline, without a language model.
    works_offline: bool
    min_sources: int = 1


GENERATORS: dict[str, Generator] = {
    g.kind: g
    for g in (
        Generator(
            "summary",
            "Summary",
            "Write a summary of the sources: a two-sentence overview, then the main points "
            "grouped under short headings.",
            works_offline=True,
        ),
        Generator(
            "compare",
            "Comparison",
            "Compare the sources: where they agree, where they disagree or differ, and what "
            "only one of them covers. Name the source for each point. Use a table only if it "
            "fits naturally.",
            works_offline=False,
            min_sources=2,
        ),
        Generator(
            "study_guide",
            "Study guide",
            "Write a study guide: key concepts with one-line definitions, the most important "
            "facts, and five review questions with short answers.",
            works_offline=True,
        ),
        Generator(
            "faq",
            "FAQ",
            "Write a FAQ of 6 to 10 questions a reader of these sources would ask, each with "
            "a short answer.",
            works_offline=False,
        ),
        Generator(
            "quiz",
            "Quiz",
            "Write a quiz of 8 multiple-choice questions (options A to D) about the sources, "
            "followed by an answer key that cites the passage for each answer.",
            works_offline=False,
        ),
        Generator(
            "flashcards",
            "Flashcards",
            "Write 12 flashcards as a Markdown list in the form '**Q:** question — **A:** "
            "answer [label]'. One fact per card.",
            works_offline=False,
        ),
        Generator(
            "brief",
            "Research brief",
            "Write a research brief with these sections: Background, Key findings, Evidence "
            "and limits, Open questions.",
            works_offline=True,
        ),
    )
}
