"""Scripted stand-ins for language-model providers, shared by the tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

from privia_llm.base import ChatMessage, GenerationOptions, GenerationResult, LLMProvider
from privia_llm.registry import ProviderRegistry
from privia_shared.config import Settings
from privia_shared.domain import ModelInfo


class Fake(LLMProvider):
    """A scripted provider: each call pops the next outcome."""

    def __init__(self, name: str, outcomes: list[Any], *, cloud: bool = True) -> None:
        super().__init__(f"{name}-model")
        self.name = name
        self.label = name.title()
        self.location = "cloud" if cloud else "local"
        self.sends_data_off_device = cloud
        self.outcomes = list(outcomes)
        self.calls = 0

    def _next(self) -> Any:
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def generate(
        self, messages: Sequence[ChatMessage], options: GenerationOptions | None = None
    ) -> GenerationResult:
        text = self._next()
        return GenerationResult(text=f"{self.name}:{text}", model=self.model, provider=self.name)

    async def stream(
        self, messages: Sequence[ChatMessage], options: GenerationOptions | None = None
    ) -> AsyncIterator[str]:
        outcome = self._next()
        if isinstance(outcome, list):
            for part in outcome:
                if isinstance(part, Exception):
                    raise part
                yield part
        else:
            yield f"{self.name}:{outcome}"

    async def health_check(self) -> ModelInfo:
        return ModelInfo(
            provider=self.name, model=self.model, available=True, location=self.location
        )


class FakeRegistry(ProviderRegistry):
    """A registry whose providers are fakes and whose keys are a set."""

    def __init__(self, settings: Settings, fakes: dict[str, Fake], keys: set[str]) -> None:
        super().__init__(settings)
        self.fakes = fakes
        self.keys = keys

    def key_source(self, provider_id: str):  # type: ignore[override]
        return "secret_store" if provider_id in self.keys else None

    def provider(self, provider_id: str, model: str | None = None):  # type: ignore[override]
        return self.fakes[provider_id]
